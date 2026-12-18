"""Pedido de férias dos terapeutas, colhido pela Sofia (30/11/2026).

Pedido da Thainá: o terapeuta escreve para o número da Sofia, ela pergunta o
período, se ele já conversou com o supervisor e se já conversou com os
pacientes, registra, e a coordenação dá o parecer pelo painel. Na hora de
encaminhar um paciente, a tela mostra quem tem férias pedidas ou aprovadas.

Como se encaixa no resto:

- **Só para conversa de terapeuta** (`conversa.eh_terapeuta`). Até aqui o texto
  de terapeuta recebia a resposta fixa "este número não lê respostas"; agora ele
  passa por um turno do modelo com `prompt/terapeuta.md` e uma ferramenta só,
  `registrar_pedido_ferias`. Botões de lembrete e de encaminhamento continuam
  sendo tratados antes, em código (`webhook._responder_a_terapeuta`).
- **O pedido mora na Sofia, não no Hamilton** (tabela `pedido_ferias`). Liga ao
  terapeuta pelo `terapeuta_id` que o Hamilton devolve ao reconhecer o telefone.
- **O parecer é da coordenação, no painel** (card "Férias para dar parecer" da
  tela Hoje, e dentro da conversa do terapeuta). Desde 18/12 a aprovação é
  avisada ao terapeuta pela Sofia (`avisar_parecer`), e a recusa também: ela
  diz que não foi aprovado e que a coordenação conversa com ele por aqui.
- **As datas são as que o terapeuta escreveu** (Thainá, 30/11): a Sofia não
  calcula "duas semanas a partir do dia 10". O código confere que o dia de início
  e o de fim (ou o da volta) aparecem nas mensagens dele (`dias_escritos`).
- **Qualquer outro assunto vai para a coordenação** (Thainá, 30/11): ferramenta
  `passar_para_coordenacao`, que escala a conversa como a de paciente (modo
  humano, fila Hoje e alerta). Antes a Sofia mandava falar com o Alan ou o Victor.
  Se a fala prometer passar e a ferramenta não vier, o código escala do mesmo
  jeito (`_prometeu_passar`), e a IA fora também escala.
"""

import json
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa, PedidoFerias
from app.services import config_prompt, conversation, hamilton_client, llm_client, tools
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)

_DIAS_SEMANA = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")

PENDENTE, APROVADO, RECUSADO = "pendente", "aprovado", "recusado"
ROTULO_STATUS = {
    PENDENTE: "esperando parecer",
    APROVADO: "aprovadas",
    RECUSADO: "recusadas",
}

# Um pedido que ainda espera parecer é ATUALIZADO, e não duplicado, quando o
# terapeuta corrige as datas logo depois (mesma conversa) ou manda um período
# que se sobrepõe a ele. Fora disso, é outro período: vira outro pedido.
JANELA_CORRECAO = timedelta(hours=24)

# Só o que é desta conversa: a de terapeuta também guarda os lembretes de
# agenda, e eles não ajudam a colher um pedido de férias.
JANELA_HISTORICO = timedelta(hours=12)
PREFIXO_LEMBRETE = "[Lembrete automático"

MOTIVO_OUTRO_ASSUNTO = "terapeuta_assunto"
MOTIVO_FALHA_IA = "falha_ia"  # o mesmo da conversa de paciente (escalation.py)

RESPOSTA_FALHA = (
    "Não consegui te responder agora. Passei sua mensagem para a nossa coordenação "
    "clínica, que te responde por aqui."
)
# Quando a ferramenta passou a conversa e o modelo não escreveu nada depois.
AVISO_PASSEI = "Passei para a nossa coordenação clínica. Ela te responde por aqui."


# Recesso segue o mesmo caminho das férias (Thainá, 03/12/2026).
NOMES_TIPO = {"ferias": "Férias", "recesso": "Recesso"}


def nome_tipo(pedido) -> str:
    return NOMES_TIPO.get(getattr(pedido, "tipo", None) or "ferias", "Férias")


# Sai logo depois de um pedido NOVO ser registrado (não na correção de datas).
TEXTO_RECOMENDACOES = (
    "Enquanto a coordenação avalia, algumas recomendações: converse com seu supervisor "
    "sobre o período, se ainda não conversou. Avise seus pacientes com antecedência, "
    "assim que o pedido for aprovado. E veja se algum paciente precisa de atenção "
    "especial na sua ausência, por risco ou por estar num momento delicado. Se houver, "
    "combine com o supervisor como fica o cuidado dele: manter alguma sessão, deixar um "
    "contato de referência ou outra forma de acompanhamento."
)


def hoje() -> date:
    """O dia em Brasília. O fuso é lido aqui, e não no import, como em
    `escalation.quando_responde`: máquina sem a base de fusos não derruba a app."""
    return datetime.now(ZoneInfo("America/Sao_Paulo")).date()


def _br(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def periodo(pedido: PedidoFerias) -> str:
    return f"{_br(pedido.data_inicio)} a {_br(pedido.data_fim)}"


# --------------------------------------------------------------------------- #
# A conversa


async def _quem_e(numero: str) -> dict:
    """`{terapeuta_id, nome}` pelo Hamilton. Vazio se ele não reconhecer o número
    (conversa marcada à mão) ou estiver fora: o pedido vale do mesmo jeito."""
    try:
        achado = await hamilton_client.get_hamilton_client().terapeuta_por_telefone(numero)
    except hamilton_client.HamiltonError as exc:
        logger.warning("Férias: não deu para saber quem é %s: %s", mascarar_telefone(numero), exc)
        return {}
    return achado if isinstance(achado, dict) and achado.get("terapeuta") else {}


async def pedidos_da_conversa(db: AsyncSession, conversa_id: int) -> list[PedidoFerias]:
    q = (
        select(PedidoFerias)
        .where(PedidoFerias.conversa_id == conversa_id)
        .order_by(PedidoFerias.criado_em.desc(), PedidoFerias.id.desc())
    )
    return list((await db.execute(q)).scalars().all())


def _descrever_pedidos(pedidos: list[PedidoFerias], dia: date) -> str:
    vigentes = [p for p in pedidos if p.data_fim >= dia]
    if not vigentes:
        return "Nenhum pedido em aberto."
    return "\n".join(f"- {periodo(p)}: {ROTULO_STATUS.get(p.status, p.status)}" for p in vigentes)


def montar_prompt(nome: str | None, pedidos: list[PedidoFerias], dia: date | None = None) -> str:
    dia = dia or hoje()
    trocas = {
        "{{NOME_TERAPEUTA}}": (nome or "").strip() or "um terapeuta da equipe",
        "{{DATA_HOJE}}": f"{_DIAS_SEMANA[dia.weekday()]}, {_br(dia)}",
        "{{PEDIDOS_DO_TERAPEUTA}}": _descrever_pedidos(pedidos, dia),
    }
    texto = config_prompt.texto("prompt_terapeuta")
    for token, valor in trocas.items():
        texto = texto.replace(token, valor)
    return texto


async def _historico(db: AsyncSession, conversa: Conversa) -> list[dict]:
    desde = datetime.now(timezone.utc) - JANELA_HISTORICO
    historico = await conversation.carregar_historico(db, conversa, desde=desde)
    return [
        m
        for m in historico
        if not (m.get("role") == "assistant" and (m.get("content") or "").startswith(PREFIXO_LEMBRETE))
    ]


async def responder(db: AsyncSession, conversa: Conversa, numero: str) -> None:
    """Um turno da conversa com terapeuta (no lugar do turno de paciente)."""
    from app.routers import webhook  # o webhook importa este módulo

    quem = await _quem_e(numero)
    pedidos = await pedidos_da_conversa(db, conversa.id)
    system_prompt = montar_prompt(quem.get("nome"), pedidos)
    historico = await _historico(db, conversa)
    escritos = dias_escritos(historico)
    cliente = llm_client.get_llm_client()
    passou = False
    try:
        resposta = await cliente.gerar_resposta(
            historico, tools=tools.TOOLS_TERAPEUTA, system_prompt=system_prompt
        )
        texto = resposta.texto or ""
        if resposta.tool_calls:
            resultados = []
            for tc in resposta.tool_calls:
                if tc.name == tools.REGISTRAR_PEDIDO_FERIAS:
                    res = await registrar(db, conversa, tc.arguments or {}, quem, escritos)
                elif tc.name == tools.PASSAR_PARA_COORDENACAO and not passou:
                    res = await passar_para_coordenacao(db, conversa, tc.arguments or {}, quem)
                    passou = True
                else:
                    res = {"status": "ferramenta_desconhecida"}
                resultados.append((tc, res))
            final = await cliente.gerar_resposta(
                [*historico, _mensagem_assistente(resposta, resultados), *_mensagens_tool(resultados)],
                system_prompt=system_prompt,
            )
            novo = any(
                tc.name == tools.REGISTRAR_PEDIDO_FERIAS and res.get("status") == "registrado"
                for tc, res in resultados
            )
            texto = final.texto or texto or (AVISO_PASSEI if passou else "")
            if novo:
                texto = f"{texto}\n\n{TEXTO_RECOMENDACOES}" if texto.strip() else TEXTO_RECOMENDACOES
        elif _prometeu_passar(texto):
            # Rede de proteção: disse que passou e não chamou a ferramenta. Sem
            # isto o terapeuta esperaria uma resposta que ninguém sabe que deve.
            logger.warning("Conversa de terapeuta %s: prometeu passar sem a ferramenta", conversa.id)
            await _escalar(
                db, conversa, quem, MOTIVO_OUTRO_ASSUNTO,
                "Registrada automaticamente: a Sofia disse ao terapeuta que passava para a "
                f'coordenação e não passou. O que ela disse: "{texto.strip()[:300]}"',
            )
    except llm_client.LLMError:
        logger.error("LLM falhou na conversa de terapeuta %s", conversa.id)
        texto = RESPOSTA_FALHA
        if not passou:
            await _escalar(
                db, conversa, quem, MOTIVO_FALHA_IA,
                "A IA da Sofia falhou ao responder este terapeuta. Ele não recebeu "
                "resposta da Sofia; responda por aqui.",
            )
    await db.commit()
    if texto.strip():
        await webhook._enviar_em_bolhas(db, conversa, numero, texto)


# "vou passar para a coordenação", "passei para a nossa coordenação clínica".
# Só em primeira pessoa: "a coordenação clínica vai conferir" é o fim normal do
# pedido de férias. E a frase que fala do pedido ou das férias também não conta:
# é o pedido indo para o parecer, que só a ferramenta de registro grava.
_PROMESSA_DE_PASSAR = re.compile(
    r"\b(?:vou|irei)\s+(?:ja\s+)?(?:passar|repassar|encaminhar|levar|avisar|chamar|acionar)\b"
    r"[^.!?\n]{0,70}?\bcoordenac"
    r"|\b(?:passei|repassei|encaminhei|avisei|chamei|acionei)\b[^.!?\n]{0,40}?\bcoordenac",
    re.IGNORECASE,
)


def _sem_acento(texto: str) -> str:
    n = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in n if not unicodedata.combining(c))


def _prometeu_passar(texto: str | None) -> bool:
    for frase in re.split(r"(?<=[.!?])\s+|\n+", _sem_acento(texto or "")):
        if _PROMESSA_DE_PASSAR.search(frase) and not re.search(r"pedido|ferias", frase, re.I):
            return True
    return False


def _mensagem_assistente(resposta, resultados) -> dict:
    return {
        "role": "assistant",
        "content": resposta.texto or "",
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
            for tc, _ in resultados
        ],
    }


def _mensagens_tool(resultados) -> list[dict]:
    return [
        {"role": "tool", "tool_call_id": tc.id, "content": json.dumps(res, ensure_ascii=False)}
        for tc, res in resultados
    ]


# --------------------------------------------------------------------------- #
# O registro


def _data(valor) -> date | None:
    try:
        return date.fromisoformat(str(valor or "").strip()[:10])
    except ValueError:
        return None


# Número de 1 ou 2 algarismos solto: "5", "05/01", "dia 20". O "20" de "2027"
# não conta.
_NUMERO_SOLTO = re.compile(r"(?<!\d)\d{1,2}(?!\d)")

DATAS_NAO_ESCRITAS = (
    "Ele ainda não escreveu o dia em que as férias começam e o dia em que terminam. "
    "Não calcule datas: peça a ele os dois dias, com dia e mês."
)


def dias_escritos(historico: list[dict]) -> set[int]:
    """Os números de 1 a 31 que o terapeuta escreveu nesta conversa."""
    texto = " ".join(str(m.get("content") or "") for m in historico if m.get("role") == "user")
    return {int(n) for n in _NUMERO_SOLTO.findall(texto) if 1 <= int(n) <= 31}


def validar(
    argumentos: dict, dia: date | None = None, escritos: set[int] | None = None
) -> tuple[dict | None, str | None]:
    """Os campos prontos para gravar, ou o motivo de recusa (vai ao modelo).

    `escritos` são os números que o terapeuta escreveu (`dias_escritos`): o dia
    de início tem de estar lá, e o de fim também, ou o dia seguinte a ele ("volto
    dia 21" é férias até o dia 20). Sem `escritos`, a conferência não acontece.
    """
    dia = dia or hoje()
    inicio, fim = _data(argumentos.get("data_inicio")), _data(argumentos.get("data_fim"))
    if inicio is None or fim is None:
        return None, "Datas ilegíveis: mande data_inicio e data_fim como AAAA-MM-DD."
    if escritos is not None and (
        inicio.day not in escritos or not {fim.day, (fim + timedelta(days=1)).day} & escritos
    ):
        return None, DATAS_NAO_ESCRITAS
    if fim < inicio:
        return None, "O último dia de férias vem antes do primeiro. Confirme o período com ele."
    if fim < dia:
        return None, "Esse período já passou. Confirme as datas com ele."
    supervisor = argumentos.get("conversou_supervisor")
    pacientes = argumentos.get("conversou_pacientes")
    if not isinstance(supervisor, bool) or not isinstance(pacientes, bool):
        return None, "Falta saber se ele conversou com o supervisor e com os pacientes (sim ou não)."
    observacao = str(argumentos.get("observacao") or "").strip()[:1000] or None
    tipo = argumentos.get("tipo") if argumentos.get("tipo") in NOMES_TIPO else "ferias"
    return {
        "tipo": tipo,
        "data_inicio": inicio,
        "data_fim": fim,
        "conversou_supervisor": supervisor,
        "conversou_pacientes": pacientes,
        "observacao": observacao,
    }, None


def _sobrepoe(pedido: PedidoFerias, inicio: date, fim: date) -> bool:
    return pedido.data_inicio <= fim and inicio <= pedido.data_fim


def _utc(valor: datetime) -> datetime:
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


async def registrar(
    db: AsyncSession,
    conversa: Conversa,
    argumentos: dict,
    quem: dict,
    escritos: set[int] | None = None,
) -> dict:
    """Grava (ou corrige) o pedido e avisa a equipe. Devolve o resultado da tool."""
    campos, erro = validar(argumentos, escritos=escritos)
    if erro:
        return {"status": "invalido", "motivo": erro}

    agora = datetime.now(timezone.utc)
    alvo = None
    for p in await pedidos_da_conversa(db, conversa.id):
        if p.status != PENDENTE:
            continue
        recente = agora - _utc(p.criado_em) < JANELA_CORRECAO if p.criado_em else False
        if recente or _sobrepoe(p, campos["data_inicio"], campos["data_fim"]):
            alvo = p
            break

    mudou_periodo = True
    if alvo is None:
        alvo = PedidoFerias(conversa_id=conversa.id, status=PENDENTE, **campos)
        db.add(alvo)
        atualizado = False
    else:
        mudou_periodo = (alvo.data_inicio, alvo.data_fim) != (
            campos["data_inicio"],
            campos["data_fim"],
        )
        for chave, valor in campos.items():
            setattr(alvo, chave, valor)
        atualizado = True
    if quem.get("terapeuta_id") is not None:
        alvo.terapeuta_id = quem.get("terapeuta_id")
    if quem.get("nome"):
        alvo.terapeuta_nome = str(quem["nome"])[:150]
    await db.commit()

    if mudou_periodo:
        await _avisar_equipe(db, conversa, alvo, atualizado)
    logger.info(
        "Pedido de férias %s %s (conversa %s)",
        alvo.id,
        "atualizado" if atualizado else "registrado",
        conversa.id,
    )
    return {
        "status": "atualizado" if atualizado else "registrado",
        "periodo": periodo(alvo),
        "proximo_passo": "a coordenação clínica confere e dá o parecer por aqui",
    }


def _sim_nao(valor: bool) -> str:
    return "sim" if valor else "não"


async def _avisar_equipe(db: AsyncSession, conversa: Conversa, pedido: PedidoFerias, mudou: bool) -> None:
    """Mesmo template `alerta_thaina` das escaladas: nenhum template novo na Meta."""
    from app.services import escalation  # escalation importa coisas do webhook

    nome = pedido.terapeuta_nome or _nome_de(conversa, {})
    rotulo = (
        f"{'mudou as datas: ' if mudou else 'pediu '}{nome_tipo(pedido).lower()}: {periodo(pedido)} "
        f"(supervisor: {_sim_nao(pedido.conversou_supervisor)}; "
        f"pacientes avisados: {_sim_nao(pedido.conversou_pacientes)})"
    )
    try:
        await escalation.alertar_equipe(db, nome, rotulo)
    except Exception:  # noqa: BLE001 — o pedido já está no painel
        logger.exception("Pedido de férias %s registrado mas o alerta não saiu", pedido.id)


# --------------------------------------------------------------------------- #
# Outro assunto: vai para a coordenação


def _nome_de(conversa: Conversa, quem: dict) -> str:
    return (
        quem.get("nome")
        or (conversa.dados_coletados or {}).get("nome_terapeuta")
        or conversa.numero_whatsapp
    )


async def passar_para_coordenacao(
    db: AsyncSession, conversa: Conversa, argumentos: dict, quem: dict
) -> dict:
    """O que não é pedido de férias: a conversa passa para a coordenação."""
    assunto = str(argumentos.get("assunto") or "").strip()[:500]
    contexto = "Terapeuta pediu para falar com a coordenação" + (f": {assunto}" if assunto else ".")
    await _escalar(db, conversa, quem, MOTIVO_OUTRO_ASSUNTO, contexto)
    return {
        "status": "passado",
        "proximo_passo": "a coordenação clínica assume esta conversa e responde por aqui",
    }


async def _escalar(
    db: AsyncSession, conversa: Conversa, quem: dict, motivo: str, contexto: str
) -> None:
    """Como a escalada de paciente: modo humano, linha na fila Hoje e alerta.

    O alerta leva só o rótulo do motivo: o assunto pode citar paciente e fica no
    contexto da escalada, que a coordenação lê no painel.
    """
    from app.services import escalation  # escalation importa coisas do webhook

    await escalation.registrar_escalada(db, conversa, motivo, contexto)
    await db.commit()
    try:
        await escalation.alertar_equipe(
            db, _nome_de(conversa, quem), tools.MOTIVO_LABELS.get(motivo, motivo)
        )
    except Exception:  # noqa: BLE001 — a escalada já está na fila Hoje
        logger.exception("Conversa de terapeuta %s escalada mas o alerta não saiu", conversa.id)


# --------------------------------------------------------------------------- #
# O painel


def _item(pedido: PedidoFerias) -> dict:
    return {
        "id": pedido.id,
        "conversa_id": pedido.conversa_id,
        "nome": pedido.terapeuta_nome or "Terapeuta sem cadastro reconhecido",
        "periodo": periodo(pedido),
        "tipo": nome_tipo(pedido),
        "dias": (pedido.data_fim - pedido.data_inicio).days + 1,
        "supervisor": pedido.conversou_supervisor,
        "pacientes": pedido.conversou_pacientes,
        "observacao": pedido.observacao,
        "status": pedido.status,
        "status_rotulo": ROTULO_STATUS.get(pedido.status, pedido.status),
        "quando": pedido.criado_em,
        "pendente": pedido.status == PENDENTE,
        "decidido_em": pedido.decidido_em,
        "decidido_por": pedido.decidido_por,
    }


async def pendentes(db: AsyncSession) -> list[dict]:
    """Os que esperam parecer, mais antigos primeiro (card da tela Hoje)."""
    q = (
        select(PedidoFerias)
        .where(PedidoFerias.status == PENDENTE)
        .order_by(PedidoFerias.criado_em.asc(), PedidoFerias.id.asc())
    )
    return [_item(p) for p in (await db.execute(q)).scalars().all()]


async def na_conversa(db: AsyncSession, conversa_id: int, dia: date | None = None) -> list[dict]:
    """Os pedidos que a tela da conversa mostra, mais novos primeiro: os que ainda
    não acabaram, com o parecer e quem deu, e os que seguem esperando parecer.

    O card da Hoje perde o pedido assim que alguém decide; sem isto, quem abria a
    conversa não tinha como saber que ele já estava aprovado (15/12/2026).
    """
    dia = dia or hoje()
    return [
        _item(p)
        for p in await pedidos_da_conversa(db, conversa_id)
        if p.status == PENDENTE or p.data_fim >= dia
    ]


async def decidir(
    db: AsyncSession, pedido_id: int, aprovado: bool, usuario: str
) -> PedidoFerias | None:
    pedido = await db.get(PedidoFerias, pedido_id)
    if pedido is None:
        return None
    novo = APROVADO if aprovado else RECUSADO
    # Só na mudança: um segundo clique em "Aprovar" não avisa o terapeuta de novo.
    pedido.mudou_agora = pedido.status != novo
    pedido.status = novo
    pedido.decidido_em = datetime.now(timezone.utc)
    pedido.decidido_por = (usuario or "")[:50] or None
    await db.commit()
    return pedido


# --------------------------------------------------------------------------- #
# Aviso da aprovação ao terapeuta (Thainá, 18/12/2026)
#
# Até aqui marcar "Aprovar" não mandava nada (decisão de 30/11) e o terapeuta
# ficava sem saber. Agora a Sofia avisa os dois pareceres. Na recusa ela não dá
# motivo: diz que a coordenação conversa com ele por aqui.

CHAVE_AVISO_PENDENTE = "aviso_ferias_pendente"


def texto_recusado(pedido: PedidoFerias) -> str:
    primeiro = (str(pedido.terapeuta_nome or "").split() or [""])[0]
    saudacao = f"Oi, {primeiro}." if primeiro else "Oi."
    if (getattr(pedido, "tipo", None) or "ferias") == "recesso":
        pedido_de = f"Seu pedido de recesso de {periodo(pedido)}"
    else:
        pedido_de = f"Seu pedido de férias de {periodo(pedido)}"
    return (f"{saudacao} {pedido_de} não foi aprovado. A coordenação vai conversar com "
            "você por aqui sobre isso.")


def texto_aprovado(pedido: PedidoFerias) -> str:
    primeiro = (str(pedido.terapeuta_nome or "").split() or [""])[0]
    saudacao = f"Oi, {primeiro}!" if primeiro else "Oi!"
    if (getattr(pedido, "tipo", None) or "ferias") == "recesso":
        aprovado = f"Seu recesso de {periodo(pedido)} foi aprovado pela coordenação."
    else:
        aprovado = f"Suas férias de {periodo(pedido)} foram aprovadas pela coordenação."
    return f"{saudacao} {aprovado} Lembre de avisar seus pacientes com antecedência."


async def avisar_parecer(db: AsyncSession, pedido: PedidoFerias) -> str:
    """Manda o aviso ao terapeuta. Devolve: "avisado" (texto saiu), "convite"
    (janela fechada: saiu o template de início e o aviso espera a resposta dele),
    "sem_janela" (fechada e sem template) ou "erro"."""
    from app.services import inicio_contato, whatsapp_client

    conversa = await db.get(Conversa, pedido.conversa_id)
    if conversa is None:
        return "erro"
    texto = texto_aprovado(pedido) if pedido.status == APROVADO else texto_recusado(pedido)
    try:
        if inicio_contato.janela_aberta(await inicio_contato.janela_ate(db, conversa)):
            await conversation.enviar_texto_e_registrar(db, conversa, texto)
            return "avisado"
        convites = inicio_contato.convites_disponiveis()
        if not convites:
            return "sem_janela"
        convite = convites[0]
        nome = (str(pedido.terapeuta_nome or "").split() or ["tudo bem"])[0]
        resposta = await whatsapp_client.enviar_template(
            conversa.numero_whatsapp, convite.template, [nome] if convite.com_nome else None)
        await conversation.registrar_mensagem_enviada(
            db, conversa, texto=convite.texto_no_painel(nome), tipo="template",
            whatsapp_message_id=whatsapp_client.id_da_resposta(resposta))
    except whatsapp_client.WhatsAppError as exc:
        logger.error("Aviso de férias aprovadas (pedido %s) não saiu: %s", pedido.id, exc)
        return "erro"
    conversa.dados_coletados = {**(conversa.dados_coletados or {}), CHAVE_AVISO_PENDENTE: texto}
    await db.commit()
    return "convite"


async def entregar_aviso_pendente(db: AsyncSession, conversa: Conversa) -> bool:
    """O terapeuta respondeu ao convite: a janela abriu e o aviso sai. Uma vez só."""
    texto = (conversa.dados_coletados or {}).get(CHAVE_AVISO_PENDENTE)
    if not texto:
        return False
    conversa.dados_coletados = {
        k: v for k, v in (conversa.dados_coletados or {}).items() if k != CHAVE_AVISO_PENDENTE}
    await db.commit()
    await conversation.enviar_texto_e_registrar(db, conversa, texto)
    return True


async def por_terapeuta(db: AsyncSession, ids: list[int], dia: date | None = None) -> dict[int, list[dict]]:
    """Férias pedidas ou aprovadas que ainda não acabaram, por terapeuta do
    Hamilton (tela de encaminhamento). Recusadas não aparecem."""
    ids = [i for i in ids if isinstance(i, int)]
    if not ids:
        return {}
    dia = dia or hoje()
    q = (
        select(PedidoFerias)
        .where(
            PedidoFerias.terapeuta_id.in_(ids),
            PedidoFerias.status.in_((PENDENTE, APROVADO)),
            PedidoFerias.data_fim >= dia,
        )
        .order_by(PedidoFerias.data_inicio.asc())
    )
    saida: dict[int, list[dict]] = {}
    for p in (await db.execute(q)).scalars().all():
        saida.setdefault(p.terapeuta_id, []).append(
            {
                "periodo": periodo(p),
                "status": p.status,
                "texto": f"{nome_tipo(p)} {periodo(p)} ({ROTULO_STATUS[p.status]})",
                "em_curso": p.data_inicio <= dia,
                "inicio": p.data_inicio.isoformat(),
                "fim": p.data_fim.isoformat(),
            }
        )
    return saida
