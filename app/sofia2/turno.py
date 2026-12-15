"""Um turno da Sofia-2: mensagem → etapa → modelo → ferramentas → falas.

Só para os celulares de `numeros_sofia2` (webhook). Ligadas: sem fluxo, a identificação; na
terapia, da descoberta ao "marcado". Fluxo que não é a terapia passa para a coordenadora.
As ferramentas gerais que ainda não têm implementação própria (`registrar_pedido_dados`,
`programar_retomada`, `mudar_caminho`) chamam a coordenadora com o pedido no resumo.

A identificação leva à descoberta e a ponte ao horário (atalhos de `identificacao_descoberta`):
aqui a identificação passa antes pelo aviso, e quem chega ao horário pela identificação ou
pela descoberta, sem ter pago, vai à apresentação.

A devolução (`venda_encerrada_por`) e o fim do vínculo no Hamilton encerram a venda: a
mensagem seguinte recomeça na identificação, como depois do fechamento dos 60 dias (T4.17).
"""

import logging
from functools import cache

from sqlalchemy import select

from app.models import Usuario
from app.services import (
    config_negocio,
    conversation,
    escalation,
    hamilton_client,
    llm_client,
    tools,
)
from app.sofia2 import (
    acompanhamento,
    aviso_decisao,
    confirmacao,
    coordenadora,
    faixas,
    garantias,
    horario,
    identificacao_descoberta,
    modo_equipe,
    modo_paciente,
    neuro,
    objecoes,
    pagamento_dados,
    parceiros,
    reconhecimento,
    relogio,
)
from app.sofia2 import estado as est
from app.sofia2.chamada import FERRAMENTAS_DA_VENDA, FERRAMENTAS_GERAIS, montar_system
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta
from app.sofia2.textos import carregar_fatos, carregar_prompts, textos

logger = logging.getLogger(__name__)

Falas = list[tuple[str, Botoes | None]]

OBJECOES = "terapia/objecoes"
IDENTIFICACAO = "nucleo/identificacao"
# O tipo de quebra que só troca o terapeuta (`principais.models.ALTA_REENCAMINHAMENTO` no
# Hamilton): a mensalidade continua e a pessoa segue paciente.
QUEBRA_REENCAMINHAMENTO = "Solicitação de reencaminhamento"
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
    "horario": (
        PAGAMENTO_DADOS_HORARIO,
        {**horario.FERRAMENTAS, "iniciar_troca": modo_paciente.INICIAR_TROCA},
    ),
    "marcado": (PAGAMENTO_DADOS_HORARIO, {"iniciar_troca": modo_paciente.INICIAR_TROCA}),
    **modo_paciente.ETAPAS,
}


def _prompts() -> dict[str, str]:
    return carregar_prompts(config_negocio.valor("link_detalhes"))


@cache
def _fatos() -> str:
    return carregar_fatos()


async def _crise(ctx: Contexto, argumentos: dict) -> Efeito:
    # O texto à pessoa (`crise.pessoa`) vem do chamado (`coordenadora._PARA_A_PESSOA`).
    return Efeito(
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
# O adiamento do contato com o dia dito (`prompts/acompanhamento.md`).
ACOMPANHAMENTO = (
    "terapia/acompanhamento",
    {**acompanhamento.FERRAMENTAS, "programar_retomada": DA_VENDA["programar_retomada"]},
)
DA_TERAPIA |= {"pos_sessao": ACOMPANHAMENTO, "sessenta": ACOMPANHAMENTO}
EQUIPE = ("terapia/equipe", {**modo_equipe.FERRAMENTAS, **confirmacao.FERRAMENTAS_EQUIPE})


OUTROS_FLUXOS = {"neuro": neuro, "parceiros": parceiros}


def _etapa(estado) -> tuple[str, dict[str, Ferramenta]] | None:
    """O prompt e as ferramentas da etapa; None para etapa ainda não ligada."""
    if estado.modo == "equipe":
        return EQUIPE
    if estado.fluxo is None:
        ferramentas = identificacao_descoberta.FERRAMENTAS_IDENTIFICACAO
        if estado.campos_fluxo.get(reconhecimento.QUAL_ATENDIMENTO):
            ferramentas = {**ferramentas, "como_botao": reconhecimento.ESCOLHA}
        return (IDENTIFICACAO, ferramentas)
    if estado.fluxo in OUTROS_FLUXOS:
        return OUTROS_FLUXOS[estado.fluxo].ETAPAS.get(estado.etapa)
    if estado.fluxo != "terapia":
        return None
    return DA_TERAPIA.get(estado.etapa)


async def _system(ctx: Contexto, prompt: str) -> str:
    argumentos = objecoes.argumentos_disponiveis(ctx.estado) if prompt == OBJECOES else None
    system = montar_system(_prompts(), _fatos(), ctx.estado, prompt, argumentos)
    if ctx.estado.modo == "equipe":
        return f"{system}\n\n---\n\n{await modo_equipe.contexto(ctx)}"
    if prompt == IDENTIFICACAO:
        return f"{system}\n\n---\n\n{identificacao_descoberta.destinos_de_quem_nao_procura()}"
    return system


def _disponiveis(ctx: Contexto, da_etapa: dict[str, Ferramenta]) -> dict[str, Ferramenta]:
    return {**GERAIS, **(DA_VENDA if ctx.estado.modo == "venda" else {}), **da_etapa}


async def _chamar(ctx: Contexto, motivo: str, resumo: str) -> tuple[Falas, bool]:
    """O chamado de `coordenadora.py`: (texto à pessoa, a conversa passou para ela?).

    Passou: escalada de hoje (painel e alerta). Só avisa (troca de terapeuta, problema,
    pagamento que não aparece...): alerta à equipe e a Sofia segue respondendo."""
    if motivo not in coordenadora.MOTIVOS:
        motivo, resumo = "outro", f"{motivo}: {resumo}"
    saida = await coordenadora.chamar_coordenadora(
        ctx.session, ctx.estado, motivo, resumo.strip() or "sem detalhe"
    )
    if saida.passou_a_conversa:
        motivo_escalada = motivo if motivo in tools.MOTIVO_LABELS else "outro"
        await escalation.registrar_escalada(
            ctx.session, ctx.conversa, motivo_escalada, f"{saida.quem} {saida.motivo}"
        )
        await escalation.alertar_thaina(ctx.session, ctx.conversa, motivo_escalada)
    else:
        await modo_equipe.alertar_ou_adiar(ctx, motivo, saida, saida.quem)
    return [(b, None) for b in saida.pessoa], saida.passou_a_conversa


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
        if (fluxo, etapa) == ("terapia", "paciente"):
            ctx.estado.modo = "paciente"
        if (fluxo, etapa) == ("terapia", "pagamento") != antes:
            entrada = await pagamento_dados.entrar_no_pagamento(ctx)
            mais, notas_entrada, chamou = await _efeito(ctx, entrada, "entrar_no_pagamento")
            falas += mais
            notas += notas_entrada
            if chamou:
                return falas, notas, True
    if efeito.chamar_coordenadora:
        para_a_pessoa, passou = await _chamar(ctx, *efeito.chamar_coordenadora)
        return [*falas, *para_a_pessoa], notas, passou
    return falas, notas, False


async def aplicar_efeito(ctx: Contexto, efeito: Efeito, origem: str, llm=None) -> Falas:
    """Efeito de fora de um turno (agendador, toque): muda a etapa, entra nela e chama a
    coordenadora. Com `llm`, efeito só com nota ao modelo ganha a frase dele."""
    falas, notas, chamou = await _efeito(ctx, efeito, origem)
    if chamou:
        return falas or [(escalation.aviso_passei(), None)]
    if falas or not (llm and notas):
        return falas
    historico = await conversation.carregar_historico(ctx.session, ctx.conversa)
    try:
        return await _texto_do_modelo(ctx, historico, llm, notas)
    except llm_client.LLMError:
        return []  # o efeito já valeu; só a frase de volta não sai


async def _etapa_nao_ligada(ctx: Contexto) -> Falas:
    etapa = f"{ctx.estado.fluxo}/{ctx.estado.etapa}"
    falas, _ = await _chamar(ctx, "outro", f"a Sofia-2 em teste ainda não atende a etapa {etapa}")
    return [*falas, (escalation.aviso_passei(), None)]


async def _venda_encerrada(ctx: Contexto) -> str | None:
    """Por que a venda acabou: a devolução, ou o fim do vínculo (a última quebra no Hamilton
    não é reencaminhamento e o paciente não tem terapeuta atual). None se ela segue."""
    estado = ctx.estado
    if estado.fluxo is None or estado.modo == "equipe":
        return None
    if por := estado.campos_fluxo.get("venda_encerrada_por"):
        return por
    paciente_id = modo_paciente._paciente_id(estado)
    if (estado.fluxo, estado.etapa) != ("terapia", "paciente") or not paciente_id:
        return None
    try:
        vinculo = await ctx.hamilton._ler_sofia2(f"pacientes/{paciente_id}/vinculo/")
    except hamilton_client.HamiltonError:
        return None
    quebra = vinculo.get("ultima_quebra")
    if (
        quebra
        and quebra.get("tipo") != QUEBRA_REENCAMINHAMENTO
        and not vinculo.get("terapeuta_atual")
    ):
        return "fim_do_vinculo"
    return None


async def _reconhecer(ctx: Contexto) -> tuple[Falas, bool]:
    """Primeira mensagem sem fluxo: quem é pelo Hamilton (equipe, paciente ou venda). Devolve
    (falas, a pergunta do atendimento saiu e o turno para aí)."""
    estado = ctx.estado
    if ctx.conversa.eh_terapeuta:
        estado.modo = "equipe"
    if (
        estado.modo == "equipe"
        or estado.fluxo is not None
        or not reconhecimento.precisa_reconhecer(estado)
    ):
        return [], False
    r = await reconhecimento.reconhecer(
        ctx.session, estado, ctx.conversa.numero_whatsapp
    )
    if not r.opcoes:
        return [(b, None) for b in r.bolhas], False
    est.registrar_campos(estado, **{reconhecimento.QUAL_ATENDIMENTO: True})
    *antes, ultima = r.bolhas
    if r.como_lista:  # sem lista no WhatsApp daqui: os nomes vão no texto
        ultima += "\n\n" + "\n".join(f"- {rotulo}" for rotulo, _ in r.opcoes)
    botoes = [(f"ficha_{ficha or 'outro'}", rotulo) for rotulo, ficha in r.opcoes]
    return [*((b, None) for b in antes), (ultima, botoes)], True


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
    if por := await _venda_encerrada(ctx):
        identificacao_descoberta.recomecar_venda(ctx.estado)
        await est.mudar_etapa(
            ctx.session, ctx.estado, None, None, "venda_encerrada", {"por": por}
        )
    cumprimento, perguntou = await _reconhecer(ctx)
    falas += cumprimento
    if perguntou:
        return falas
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
            system_prompt=await _system(ctx, prompt),
        )
        return [*falas, *await _aplicar(ctx, llm, historico, resp, disponiveis)]
    except llm_client.LLMError as exc:
        return [*falas, *await _falha(ctx, isinstance(exc, llm_client.LLMContaBloqueada))]


async def _falha(ctx: Contexto, conta_bloqueada: bool = False) -> Falas:
    """`falha.ia`: o modelo não respondeu, ou as garantias não deixaram nada dele. Quem é da
    equipe recebe a segunda versão e a conversa não passa; os outros passam para a coordenadora."""
    if ctx.estado.modo == "equipe":
        await escalation.alertar_thaina(ctx.session, ctx.conversa, escalation.MOTIVO_FALHA_IA)
        return [(textos()["falha.ia"].bolhas[1], None)]
    texto = await escalation.escalar_por_falha_ia(ctx.session, ctx.conversa, conta_bloqueada)
    ctx.estado.na_coordenadora_desde = relogio.agora()
    return [(texto, None)]


async def receber_anexo(ctx: Contexto, llm) -> Falas:
    """Imagem ou documento (a Sofia não vê o conteúdo). Com cobrança aberta, todo arquivo é
    tratado como comprovante e conferido no Asaas: a etapa do pagamento, ou quem já é
    paciente com a mensalidade em aberto. Fora disso, `anexo.recebido` e a coordenadora."""
    estado = ctx.estado
    efeito = None
    if (estado.fluxo, estado.etapa) == ("terapia", "pagamento") and estado.campos_fluxo.get(
        "_mensalidade"
    ):
        efeito = await pagamento_dados.conferir_pagamento(ctx, {})
    elif estado.modo == "paciente":
        efeito = await modo_paciente.conferir_pagamento(ctx, {})
        # Em dia (nota) não há cobrança aberta; sem a ficha ou sem o Hamilton, o chamado
        # do arquivo já leva a coordenadora a conferir.
        if efeito.nota_ao_modelo or efeito.chamar_coordenadora:
            efeito = None
    efeito = efeito or Efeito(chamar_coordenadora=("anexo_recebido", ""))
    return await aplicar_efeito(ctx, efeito, "anexo", llm)


async def _aplicar(
    ctx: Contexto, llm, historico, resp, disponiveis, ultima: bool = False
) -> Falas:
    """`ultima`: resposta da segunda chamada; sem fala fixa, vale o texto dela."""
    if not resp.tool_calls:
        return await _do_modelo(ctx, llm, historico, resp.texto, sozinha=True)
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
            return [*await _texto_do_modelo(ctx, historico, llm, notas, sozinha=False), *falas]
        return falas
    mudou = (ctx.estado.fluxo, ctx.estado.etapa) != etapa_antes
    if ultima or (resp.texto and not (mudou or notas)):
        return await _do_modelo(ctx, llm, historico, resp.texto, sozinha=True)
    return await _segunda_chamada(ctx, llm, historico, notas)


def _com_notas(historico, notas: list[str]) -> list:
    return [*historico, *({"role": "system", "content": n} for n in notas)]


async def _texto_do_modelo(
    ctx: Contexto, historico, llm, notas: list[str], sozinha: bool = True
) -> Falas:
    """A frase do modelo que vem antes das falas fixas (ex.: o horário que foi ocupado)."""
    etapa = _etapa(ctx.estado)
    if etapa is None:
        return []
    mensagens = _com_notas(historico, notas)
    resp = await llm.gerar_resposta(mensagens, system_prompt=await _system(ctx, etapa[0]))
    return await _do_modelo(ctx, llm, mensagens, resp.texto, sozinha)


_REFAZER = (
    "A sua resposta não foi enviada: trazia valor em reais ou o nome de alguém da equipe. "
    "Preço só sai pelas mensagens prontas, e a equipe é \"a coordenadora da clínica\". "
    "Escreva a resposta de novo, sem valor e sem nome da equipe."
)


async def _do_modelo(
    ctx: Contexto, llm, mensagens, texto: str | None, sozinha: bool
) -> Falas:
    """O texto do modelo pelas garantias de saída (`garantias.preparar`). Com valor em reais,
    ou com o nome da equipe ocupando mais da metade, o modelo refaz uma vez, sem ferramentas;
    se insistir (ou falhar), o corte vale. Nome da equipe só é cortado para quem não é da
    equipe. `sozinha`: é a resposta inteira, e não sobrar nada vira `falha.ia`."""
    if not texto:
        return []
    equipe = []
    if ctx.estado.modo != "equipe":
        equipe = (
            await ctx.session.execute(select(Usuario.nome).where(Usuario.ativo))
        ).scalars().all()
    opcoes = {
        "equipe": equipe,
        "nome_da_pessoa": ctx.estado.nome,
        "terapeuta": (ctx.estado.campos_fluxo.get("marcacao") or {}).get("primeiro_nome"),
    }
    saida = garantias.preparar(texto, **opcoes)
    if saida.refazer:
        refeito = None
        etapa = _etapa(ctx.estado)
        if etapa:
            try:
                resp = await llm.gerar_resposta(
                    _com_notas(mensagens, [_REFAZER]),
                    system_prompt=await _system(ctx, etapa[0]),
                )
                refeito = resp.texto
            except llm_client.LLMError:
                pass  # vale o corte do texto original
        saida = garantias.preparar(refeito or texto, refeita=True, **opcoes)
    if saida.bolhas:
        return [("\n\n".join(saida.bolhas), None)]
    return await _falha(ctx) if sozinha else []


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
        system_prompt=await _system(ctx, prompt),
    )
    return await _aplicar(ctx, llm, mensagens, resp, disponiveis, ultima=True)
