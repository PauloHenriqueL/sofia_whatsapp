"""Webhook do WhatsApp - Passo 5: LLM com tool calling (escalada / cadastro)"""

import asyncio
import hashlib
import hmac
import json
from types import SimpleNamespace
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.database import async_session
from app.services import (
    cadastro,
    captacao,
    cobranca,
    config_negocio,
    contato,
    conversation,
    encaminhamento,
    escalation,
    ferias,
    hamilton_client,
    inicio_contato,
    lembretes_terapeutas,
    llm_client,
    midia,
    pesquisa,
    programadas,
    push,
    reconhecimento,
    revisao,
    saida,
    sem_pagamento,
    serializacao,
    status_entrega,
    tools,
    transcricao,
    whatsapp_client,
)
from app.sofia2 import estado as estado_sofia2
from app.sofia2 import modo_equipe, turno
from app.sofia2 import relogio as relogio_sofia2
from app.sofia2.efeito import Contexto, Imagem
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook"])

# Resposta de degradação quando o LLM falha. Revisada manualmente (não passa
# pelo prompt da Sofia); segue o estilo dela: sem travessões, acolhedora.
FALLBACK_RESPOSTA = (
    "Oi, tive um probleminha técnico aqui pra te responder agora. "
    "Pode me mandar de novo daqui a pouco?"
)

# Áudio: a Sofia não transcreve; escala imediatamente pra Thainá.
AUDIO_RECEBIDO = (
    "Recebi seu áudio. Vou chamar a nossa coordenadora clínica pra te responder direito."
)

# Imagem/documento: a Sofia guarda o anexo e chama a Thainá, que abre no painel.
ANEXO_RECEBIDO = (
    "Recebi seu arquivo. Vou chamar a nossa coordenadora clínica pra dar uma olhada "
    "e te responder."
)

# Confirmação do cadastro com botões (27/11/2026). No laboratório, 2 de 3
# conversas da persona `chega-com-a-dor` terminaram no "tá tudo certo assim?": a
# pessoa passou os dados, entendeu o próximo passo e foi embora sem responder, e
# do lado de dentro não existia ficha. Um toque custa menos que uma resposta
# escrita. O modelo fecha a mensagem de confirmação com o marcador; o código o
# tira e manda a última bolha com os botões. Sem o marcador, sai texto como antes.
MARCADOR_CONFIRMAR = "[[CONFIRMAR_DADOS]]"
BOTOES_CONFIRMACAO = [("conf_sim", "Tudo certo"), ("conf_nao", "Corrigir")]

# Resposta fixa pros outros tipos sem texto (vídeo, sticker, localização...).
PEDIR_TEXTO = "Por enquanto consigo ler só mensagens de texto. Pode me escrever?"

# Sinais de crise que NÃO devem esperar a janela de agrupamento (Demanda 2 NFR):
# ao detectá-los, processa a mensagem na hora. Isto é só um gatilho de urgência;
# o acolhimento e a escalada de fato continuam sendo decididos pelo LLM (prompt).
SINAIS_CRISE = (
    "suicíd",
    "suicid",
    "me matar",
    "vou me matar",
    "quero morrer",
    "não quero mais viver",
    "nao quero mais viver",
    "tirar minha vida",
    "acabar com tudo",
    "me cortar",
    "me cortei",
    "automutil",
    "me machucar",
    "sumir do mundo",
)


def _contem_sinal_de_crise(texto: str | None) -> bool:
    t = (texto or "").lower()
    return any(sinal in t for sinal in SINAIS_CRISE)


class WebhookPayload(BaseModel):
    """Estrutura simplificada do payload do webhook Meta"""

    entry: list[dict[str, Any]] = Field(default_factory=list)


@router.get("/whatsapp")
async def verify_webhook(
    hub_mode: str = Query(..., alias="hub.mode"),
    hub_verify_token: str = Query(..., alias="hub.verify_token"),
    hub_challenge: str = Query(..., alias="hub.challenge"),
):
    """GET /webhook/whatsapp - Validação inicial do webhook (Meta)

    Meta envia um desafio na primeira configuração do webhook.
    Devemos responder com o challenge se o verify_token bater.

    Docs: https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks
    """
    logger.info(f"Webhook verification: mode={hub_mode}")

    if hub_mode != "subscribe":
        logger.warning(f"Invalid hub.mode: {hub_mode}")
        return JSONResponse({"error": "Invalid mode"}, status_code=403)

    if not hmac.compare_digest(hub_verify_token, settings.whatsapp_verify_token):
        logger.warning("Invalid verify token")
        return JSONResponse({"error": "Invalid token"}, status_code=403)

    logger.info("Webhook verified successfully")
    return Response(content=hub_challenge)


@router.post("/whatsapp")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks):
    """POST /webhook/whatsapp - Recebe mensagens do WhatsApp

    Valida assinatura, responde 200 imediatamente e processa a mensagem em
    background (persistência + resposta via LLM).

    Validação de assinatura: X-Hub-Signature-256 header com HMAC SHA256
    """
    # Validar assinatura
    x_hub_signature = request.headers.get("X-Hub-Signature-256", "")
    body = await request.body()

    if not verify_signature(body, x_hub_signature):
        logger.warning("Invalid webhook signature")
        return JSONResponse({"error": "Invalid signature"}, status_code=403)

    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        logger.error("Invalid JSON payload")
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    # LGPD: não logamos o conteúdo das mensagens (dado de saúde sensível),
    # apenas metadados (quantidade, tipos e ids).
    logger.info("Webhook recebido: %s", _resumo_payload(payload))
    # Falha de entrega (a Meta aceitou e depois não entregou) só aparece aqui.
    status_entrega.registrar_falhas(payload)

    # Responde 200 imediatamente (Meta exige <3s). Processa async.
    background_tasks.add_task(processar_payload, payload)
    return JSONResponse({"status": "received"})


def _resumo_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Resumo do payload sem conteúdo de mensagem (para logging seguro/LGPD)."""
    mensagens = extrair_mensagens(payload)
    return {
        "qtd_mensagens": len(mensagens),
        "tipos": [m.get("type") for m in mensagens],
        "ids": [m.get("id") for m in mensagens],
    }


def extrair_mensagens(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extrai a lista de mensagens recebidas do payload do webhook.

    O webhook da Meta também envia eventos de status (entregue, lido) que
    não contêm `messages`; esses são ignorados.
    """
    mensagens: list[dict[str, Any]] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            mensagens.extend(value.get("messages", []))
    return mensagens


async def processar_turno_bot(session, conversa) -> str | None:
    """Executa um turno do bot: chama o LLM (com tools), aplica as ações e
    devolve o texto a enviar ao paciente (ou None se não há nada a enviar).

    Falha do LLM cai em resposta de degradação, sem derrubar a conversa.
    """
    # Antes de qualquer coisa: se a Sofia já respondeu demais nesta conversa na
    # última hora, provavelmente é outro robô do outro lado (ver escalation).
    conversa._confirmar_com_botoes = False
    if await escalation.travar_se_for_loop(session, conversa):
        return None

    historico = await conversation.carregar_historico(session, conversa)
    # Este telefone já tem ficha no Hamilton? Uma consulta por conversa; a
    # confirmação com a pessoa é do modelo (ver services/reconhecimento.py).
    await reconhecimento.conferir(session, conversa)
    # A Sofia perguntou "você é Fulano?" no turno anterior: o código lê a
    # resposta e liga (ou não) a conversa à ficha, antes de o modelo falar.
    nota_reconhecimento = await reconhecimento.ler_resposta(session, conversa, historico)
    perguntar_quem_e = bool(reconhecimento.pendente(conversa))
    ferramentas, nota = _ferramentas_do_turno(conversa)
    if nota_reconhecimento:
        nota = "\n".join(filter(None, [nota, nota_reconhecimento]))
    if nota:
        historico = [*historico, {"role": "system", "content": nota}]
    # Sinal de crise nas últimas falas da pessoa: nenhuma escalada espera dado
    # (nem a da tool, nem a da rede). A heurística é a do debounce; errar para o
    # lado de escalar sem dados é o lado seguro.
    ultimas = [m.get("content") for m in historico if m.get("role") == "user"][-3:]
    conversa._sinal_de_crise = any(_contem_sinal_de_crise(t) for t in ultimas)
    # A Sofia pediu os dados no turno anterior para passar à Thainá: este turno
    # escala, pelo modelo ou pelo código (ver `escalation.cumprir_pendente`).
    pendente = escalation.escalada_pendente(conversa)
    if pendente is not None:
        historico = [
            *historico,
            {
                "role": "system",
                "content": escalation.NOTA_ESCALADA_PENDENTE.format(
                    motivo=pendente.get("motivo") or "outro"
                ),
            },
        ]
    # Origens do Hamilton: o modelo escolhe uma delas no cadastro em vez de
    # descrever a origem por escrito (ver services/captacao.py).
    # A pessoa respondeu ao convite de uma mensagem programada que saiu como
    # template (janela fechada): o modelo recebe o assunto que ela tinha.
    retomada = await programadas.nota_de_retomada(session, conversa)
    if retomada:
        historico = [*historico, {"role": "system", "content": retomada}]
    captacoes = await captacao.listar()
    try:
        resp = await llm_client.get_llm_client().gerar_resposta(
            historico, tools=ferramentas, captacoes=captacoes
        )
    except llm_client.LLMError as exc:
        # Antes: "probleminha técnico, me manda de novo" a cada mensagem, sem
        # ninguém saber (25-26/11, crédito da OpenAI esgotado). Agora a conversa
        # vai pra equipe e a pessoa ouve que alguém vai responder.
        logger.error(f"LLM falhou para conversa {conversa.id}; escalando pra equipe")
        return await escalation.escalar_por_falha_ia(
            session, conversa, isinstance(exc, llm_client.LLMContaBloqueada)
        )

    conversa._resultados_do_turno = None
    modo_antes = conversa.modo
    texto = await _texto_do_turno(session, conversa, historico, resp)
    if perguntar_quem_e:
        await reconhecimento.marcar_perguntado(session, conversa)
    # Sai antes da revisão: o revisor reescreve a fala e não sabe o que é o marcador.
    if texto and MARCADOR_CONFIRMAR in texto:
        texto = texto.replace(MARCADOR_CONFIRMAR, "").strip()
        # Só faz sentido para quem ainda não tem ficha e segue com a Sofia.
        conversa._confirmar_com_botoes = (
            conversa.paciente_hamilton_id is None and conversa.modo == "bot"
        )
    if pendente is not None:
        texto = await escalation.cumprir_pendente(session, conversa, pendente, texto)
    # Confere a fala contra as regras críticas antes de sair (ver services/revisao.py):
    # "ficou registrado" sem ferramenta, nome errado, repetição. Falha aberta.
    acoes = list(getattr(conversa, "_resultados_do_turno", None) or [])
    if modo_antes != "humano" and conversa.modo == "humano":
        # Escalada feita pelo CÓDIGO (`cumprir_pendente`, `rede_de_promessa`): não
        # passa por tool, e sem isto o revisor tomaria o "passei a conversa pra
        # Thainá" como ação que não aconteceu e apagaria o aviso.
        acoes.append(
            (SimpleNamespace(name=tools.ESCALAR_PARA_THAINA), {"status": "escalado"})
        )
    return await revisao.revisar(conversa, historico, texto, acoes)


async def _texto_do_turno(session, conversa, historico, resp) -> str | None:
    """Aplica as ações do modelo e devolve a fala a enviar."""
    # Conversa normal, sem ações: devolve o texto gerado. Antes, confere se a
    # fala prometeu acionar a Thainá sem chamar a tool — se prometeu, a escalada
    # é registrada aqui, ou fica pendente pedindo os dados (ver
    # `escalation.rede_de_promessa`).
    if not resp.tool_calls:
        return await escalation.rede_de_promessa(session, conversa, resp.texto)

    # Executa cada ferramenta e coleta os resultados pro round-trip.
    resultados = []
    for tc in resp.tool_calls:
        resultado = await _executar_tool(session, conversa, tc)
        resultados.append((tc, resultado))
    # A revisão precisa saber o que de fato foi feito neste turno.
    conversa._resultados_do_turno = resultados

    # Segundo turno: devolve os resultados ao modelo pra ele gerar a fala final.
    texto_final = await _finalizar_apos_tools(historico, resp, resultados)
    status = {
        res.get("status")
        for tc, res in resultados
        if tc.name == tools.ESCALAR_PARA_THAINA and isinstance(res, dict)
    }
    escalou = "escalado" in status
    # A escalada foi segurada para pedir os dados: a fala deste turno é o pedido
    # ("passo pra ela assim que você mandar"), e a rede não pode tomá-la como
    # promessa e escalar por cima.
    pediu_dados = "faltam_dados" in status
    if texto_final:
        # Chamou outra tool (ex.: desconto) e, na fala final, prometeu a Thainá.
        if not escalou and not pediu_dados:
            return await escalation.rede_de_promessa(session, conversa, texto_final)
        return texto_final

    # Sem texto do modelo: usa um default seguro conforme a ação tomada.
    if escalou:
        return escalation.escalada_fallback()
    if pediu_dados:
        faltam = next(
            res["faltam_campos"] for tc, res in resultados if res.get("status") == "faltam_dados"
        )
        return escalation.pedido_de_dados(faltam)
    return await escalation.rede_de_promessa(session, conversa, resp.texto)


def _ferramentas_do_turno(conversa) -> tuple[list[dict], str | None]:
    """As ferramentas deste turno e, se houver, uma nota de contexto pro modelo.

    As do encaminhamento só aparecem quando há o que responder: com proposta de
    horário aberta, a resposta escrita dela vira aceite ou recusa no Hamilton
    (antes, o "não" escrito só escalava e o paciente sumia da fila)."""
    ferramentas = list(tools.TOOLS)
    notas = []
    if encaminhamento.proposta_aberta(conversa) is not None:
        ferramentas.append(tools.TOOL_RESPONDER_PROPOSTA)
        notas.append(
            "A equipe mandou a esta pessoa uma proposta de horário (a última mensagem "
            "de proposta no histórico) e ela ainda não respondeu pelos botões. Se ela "
            "aceitar ou recusar por escrito, chame `responder_proposta`. Recusa não é "
            "motivo de escalada."
        )
        opcoes = encaminhamento.opcoes_abertas(conversa)
        if len(opcoes) >= 2:
            notas.append(
                "Foram DUAS opções, e ela escolhe uma: "
                + "; ".join(f"opção {n}: {d}" for n, d in sorted(opcoes.items()))
                + ". Ao chamar `responder_proposta`, diga em `opcao` qual."
            )
    if encaminhamento.recusa_sem_motivo(conversa) is not None:
        ferramentas.append(tools.TOOL_REGISTRAR_MOTIVO_RECUSA)
        notas.append(
            "Esta pessoa recusou a última proposta de horário sem dizer o porquê. Se ela "
            "contar o que não serviu, chame `registrar_motivo_recusa`."
        )
    fichas = reconhecimento.pendente(conversa)
    if fichas:
        notas.append(reconhecimento.nota_de_confirmacao(fichas))
    ja_paciente = reconhecimento.nota_de_paciente(conversa)
    if ja_paciente:
        notas.append(ja_paciente)
    return ferramentas, ("\n".join(notas) or None)


async def _executar_tool(session, conversa, tc: llm_client.ToolCall) -> dict:
    """Executa uma chamada de ferramenta e devolve o resultado estruturado."""
    if tc.name == tools.RESPONDER_PROPOSTA:
        return await encaminhamento.responder_proposta_por_texto(
            session, conversa, bool(tc.arguments.get("aceitou")), tc.arguments.get("motivo") or "",
            opcao=tc.arguments.get("opcao"),
        )
    if tc.name == tools.PROGRAMAR_RETOMADA:
        return await programadas.programar_pela_sofia(session, conversa, tc.arguments or {})
    if tc.name == tools.REGISTRAR_MOTIVO_RECUSA:
        return await encaminhamento.registrar_motivo_recusa_paciente(
            session, conversa, tc.arguments.get("motivo") or ""
        )
    if tc.name == tools.ESCALAR_PARA_THAINA:
        motivo = tc.arguments.get("motivo", "outro")
        if motivo not in tools.MOTIVOS_ESCALADA:
            motivo = "outro"
        contexto = tc.arguments.get("contexto")
        # O que a pessoa passou vai pra ficha (a Thainá abre a conversa e vê).
        escalation.guardar_dados_da_escalada(conversa, tc.arguments)
        faltam = escalation.faltam_dados(
            conversa, motivo, recusou=tc.arguments.get("recusou_passar_dados") is True
        )
        if faltam:
            # Primeira tentativa sem os dados: segura e manda pedir (uma vez só).
            escalation.marcar_pendente(conversa, motivo, contexto)
            logger.info("Conversa %s: escalada segurada para pedir os dados", conversa.id)
            return {
                "status": "faltam_dados",
                "faltam": escalation.rotulos(faltam),
                "faltam_campos": faltam,
                "instrucao": escalation.INSTRUCAO_PEDIR_DADOS,
            }
        await escalation.registrar_escalada(session, conversa, motivo, contexto)
        alertada = await escalation.alertar_thaina(session, conversa, motivo)
        return {
            "status": "escalado",
            "thaina_alertada": alertada,
            "instrucao": (
                "A conversa já está com a equipe. Diga que a coordenadora clínica continua "
                f"com ela por aqui {escalation.quando_responde()}, com essas palavras para o "
                "prazo."
                + ("" if escalation.no_expediente() else
                   f" Diga também: {escalation.HORARIO_COORDENACAO}")
                + " Nunca diga que o aviso não chegou ou não "
                "foi entregue: isso é assunto interno, e a conversa aparece para a equipe "
                "de qualquer jeito."
            ),
        }

    if tc.name == tools.CADASTRAR_PACIENTE:
        # Mescla os dados coletados e delega pro serviço de cadastro (que garante
        # um telefone válido e faz busca-antes-de-criar no Hamilton).
        argumentos = _validar_modalidade(await _validar_captacao(tc.arguments))
        conversa.dados_coletados = {**(conversa.dados_coletados or {}), **argumentos}
        falta = cadastro.falta_responsavel(conversa)
        if falta:
            return falta
        resultado = await cadastro.cadastrar_paciente(session, conversa)
        # Sinal deste turno, só na memória (não é coluna): o convite do ORS de
        # linha de base emenda logo depois da fala de confirmação, e só quando o
        # paciente foi CRIADO agora — reencontro não é começo de processo.
        conversa._cadastro_novo_neste_turno = resultado.get("status") == "cadastrado"
        # Avisa a Thainá: sem isto ela só descobre o cadastro se abrir o painel.
        # (Cadastro feito pelo botão do painel não alerta: ela mesma clicou.)
        await escalation.alertar_cadastro(session, conversa, resultado)
        return resultado

    if tc.name == tools.OFERECER_DESCONTO:
        return await _autorizar_desconto(
            session,
            conversa,
            tc.arguments.get("motivo"),
            tc.arguments.get("valor_que_ela_consegue"),
        )

    logger.warning(f"Tool desconhecida pedida pelo modelo: {tc.name}")
    return {"status": "desconhecida"}


def _inteiro(valor) -> int | None:
    try:
        return int(float(str(valor).replace(",", ".")))
    except (TypeError, ValueError):
        return None


async def _autorizar_desconto(
    session, conversa, motivo: str | None, teto_da_pessoa=None
) -> dict:
    """Diz ao modelo quanto ele pode oferecer, e registra que ofereceu.

    O valor vem do painel (`preco_terapia_minimo`), nunca do modelo: é dinheiro
    recorrente, e um número inventado vira mensalidade errada por meses. Com o
    piso em 0 a ferramenta nega, e a objeção de preço segue pra coordenadora.

    `teto_da_pessoa` é o que ela DISSE que consegue pagar. Se for menor que o
    piso, oferecer o piso não resolve nada e só constrange (em produção, R$ 225
    foi oferecido a quem tinha dito R$ 100): a ferramenta manda passar o caso
    pra coordenadora analisar, sem citar valor.
    """
    mensalidade = int(config_negocio.valor("preco_terapia_mensal"))
    piso = int(config_negocio.valor("preco_terapia_minimo") or 0)
    if piso <= 0 or piso >= mensalidade:
        return {
            "autorizado": False,
            "instrucao": (
                "Você não pode oferecer um valor menor. Diga que quem vê valor é a "
                "coordenadora clínica e passe a conversa pra ela."
            ),
        }

    teto = _inteiro(teto_da_pessoa)
    if teto is not None and 0 < teto < piso:
        # A passagem pra coordenadora não fica na mão do modelo: no laboratório ele
        # disse "a coordenadora analisa" e nunca chamou a ferramenta, e a pessoa
        # ficaria esperando alguém que não foi avisado. Mesma regra da escalada
        # comum: pede os dados uma vez, e na resposta seguinte passa de todo jeito.
        contexto = (
            f"Disse que consegue pagar R$ {teto} por mês; o menor valor que a Sofia pode "
            f"fazer é R$ {piso}. Nenhum valor foi oferecido. {(motivo or '').strip()[:300]}"
        ).strip()
        faltam = escalation.faltam_dados(conversa, "gratuidade")
        if faltam:
            escalation.marcar_pendente(conversa, "gratuidade", contexto)
            await session.commit()
            return {
                "autorizado": False,
                "abaixo_do_piso": True,
                "status": "faltam_dados",
                "faltam": escalation.rotulos(faltam),
                "faltam_campos": faltam,
                "instrucao": (
                    "O que ela consegue pagar está abaixo do menor valor que você pode "
                    "fazer. NÃO ofereça valor nenhum. Diga que quem analisa um caso assim "
                    "é a nossa coordenadora clínica e peça agora, numa mensagem só, o que "
                    "falta (lista em `faltam`), pra ela não precisar repetir tudo. Na sua "
                    "próxima resposta a conversa passa pra coordenadora, com ou sem os dados."
                ),
            }
        await escalation.registrar_escalada(session, conversa, "gratuidade", contexto)
        await escalation.alertar_thaina(session, conversa, "gratuidade")
        return {
            "autorizado": False,
            "abaixo_do_piso": True,
            "status": "escalado",
            "instrucao": (
                "O que ela consegue pagar está abaixo do menor valor que você pode fazer, "
                "e a conversa já foi passada pra nossa coordenadora clínica analisar. Não "
                "cite valor. Diga que a coordenadora continua com ela por aqui em pouco "
                "tempo."
            ),
        }

    # Dois degraus (Thainá, 04/12/2026): a primeira oferta nunca é o piso. Primeiro
    # `preco_terapia_primeira_oferta` (R$ 220); se ainda não cabe, o piso. Depois
    # disso não baixa mais: insistir é constrangedor e baixar de novo é negociar
    # sem teto.
    degrau = int(config_negocio.valor("preco_terapia_primeira_oferta") or 0)
    tem_degrau = piso < degrau < mensalidade
    ja_ofereceu = conversa.desconto_oferecido_em is not None
    if not ja_ofereceu:
        valor = degrau if tem_degrau else piso
        conversa.desconto_oferecido_em = datetime.now(timezone.utc)
        conversa.desconto_valor = valor
        conversa.desconto_motivo = (motivo or "").strip()[:500] or None
        await session.commit()
        logger.info(
            "Valor menor autorizado (conversa=%s, de=%s, para=%s)", conversa.id, mensalidade, valor
        )
        if valor > piso:
            return {
                "autorizado": True,
                "valor_mensal": valor,
                "valor_cheio": mensalidade,
                "ja_oferecido_antes": False,
                "instrucao": (
                    f"Ofereça R$ {valor} por mês no lugar de R$ {mensalidade}. Não diga "
                    "que existe um valor ainda menor. Se ela disser que R$ "
                    f"{valor} ainda não cabe, chame esta ferramenta de novo."
                ),
            }
    elif tem_degrau and conversa.desconto_valor == degrau:
        # Segunda chamada: R$ 220 não coube, agora vai o piso.
        valor = piso
        conversa.desconto_valor = valor
        await session.commit()
        logger.info("Valor menor baixado ao piso (conversa=%s, para=%s)", conversa.id, valor)
        return {
            "autorizado": True,
            "valor_mensal": valor,
            "valor_cheio": mensalidade,
            "ja_oferecido_antes": False,
            "instrucao": (
                f"Ofereça R$ {valor} por mês. Este é o menor valor que você pode fazer: "
                "se ainda não couber, ou se ela pedir menos, diga que abaixo disso você "
                "não consegue resolver por aqui, e passe a conversa pra coordenadora "
                "clínica analisar."
            ),
        }
    else:
        valor = int(conversa.desconto_valor or piso)

    return {
        "autorizado": True,
        "valor_mensal": valor,
        "valor_cheio": mensalidade,
        "ja_oferecido_antes": ja_ofereceu,
        "instrucao": (
            f"Ofereça R$ {valor} por mês no lugar de R$ {mensalidade}. Este é o menor "
            "valor que você pode fazer: se a pessoa pedir menos, diga que abaixo disso "
            "você não consegue resolver por aqui, e passe a conversa pra coordenadora "
            "clínica analisar."
            if not ja_ofereceu
            else (
                f"Você já ofereceu R$ {valor} nesta conversa. Não baixe mais nem repita "
                "a oferta: se ela continua inviável, passe a conversa pra coordenadora "
                "clínica analisar."
            )
        ),
    }


async def _validar_captacao(argumentos: dict) -> dict:
    """Confere a origem escolhida pelo modelo contra a lista real do Hamilton.

    O `captacao_id` vem de um LLM. Um ID inventado (ou de uma captação que saiu
    do ar) não pode virar cadastro: aqui ele é descartado e o paciente cai na
    origem "não identificada", que a coordenação corrige no Hamilton. Captação
    errada contamina relatório e prestação de contas; captação vazia é só
    trabalho.

    `is_parceria` também não é aceito na palavra do modelo: quem decide se o
    atendimento é custeado por um parceiro é a flag que veio do Hamilton. Isso
    importa porque parceria significa mensalidade zero.
    """
    argumentos = dict(argumentos or {})
    captacoes = await captacao.listar()
    escolhida = captacao.resolver(argumentos.get("captacao_id"), captacoes)

    if escolhida is None:
        # Os dois casos caem em "Não sei", mas são logados SEPARADOS de propósito:
        # ID inválido é o modelo alucinando um número; ausência é ele ter pulado a
        # pergunta. Depois de gravados viram a mesma captação e a diferença some —
        # o log é o único lugar onde dá pra medir qual dos dois está acontecendo.
        if argumentos.get("captacao_id"):
            logger.warning(
                "Captação %r não existe no Hamilton; cadastro vai como 'Não sei'",
                argumentos.get("captacao_id"),
            )
        else:
            logger.info("Cadastro sem origem informada; vai como 'Não sei'")

        # "Não sei" é uma resposta, não a ausência de uma. Deixar em branco fazia
        # "a pessoa não soube dizer" ficar indistinguível de "ninguém perguntou",
        # e a origem é de onde sai a prestação de contas da ONG.
        padrao = captacao.nao_sei(captacoes)
        if padrao is not None:
            argumentos["captacao_id"] = captacao._id(padrao)
        else:
            # Sem a lista (Hamilton fora do ar) ou sem a captação cadastrada:
            # segue sem origem, como antes. Melhor cadastro sem origem que
            # cadastro travado.
            logger.warning("Captação 'Não sei' não está na lista; cadastro segue sem origem")
            argumentos.pop("captacao_id", None)
        argumentos["is_parceria"] = False
    else:
        argumentos["is_parceria"] = captacao.e_parceria(escolhida)
        # Preço fechado da origem (ex.: Rede Cidadã, R$ 200), quando houver. Vem
        # do Hamilton pelo mesmo caminho da parceria, e pelo mesmo motivo: valor
        # é dado de cadastro, não palavra do modelo.
        valor = captacao.valor_da_origem(escolhida)
        if valor:
            argumentos["vlr_sessao_origem"] = valor
    return argumentos


def _validar_modalidade(argumentos: dict) -> dict:
    """Só deixa passar a escolha da Clínica Allos quando ela pode valer.

    A flag vem do modelo e decide quanto a pessoa paga, então é conferida aqui:
    paciente de parceria não tem mensalidade (a Clínica Allos não se aplica), e
    sem preço configurado não há o que cobrar. Fora desses casos a flag fica, e
    quem diz o valor é o painel (`preco_clinica_allos`), nunca o modelo.
    """
    argumentos = dict(argumentos or {})
    if not argumentos.get("clinica_allos"):
        argumentos.pop("clinica_allos", None)
        return argumentos
    preco = int(config_negocio.valor("preco_clinica_allos") or 0)
    if argumentos.get("is_parceria") or preco <= 0:
        logger.warning("Escolha da Clínica Allos descartada (parceria ou preço não configurado)")
        argumentos.pop("clinica_allos", None)
    else:
        argumentos["clinica_allos"] = True
    return argumentos


async def _finalizar_apos_tools(historico, resp, resultados) -> str | None:
    """Round-trip: reenvia ao modelo os resultados das tools pra fala final."""
    assistant_msg = {
        "role": "assistant",
        "content": resp.texto or "",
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
    tool_msgs = [
        {
            "role": "tool",
            "tool_call_id": tc.id,
            "content": json.dumps(res, ensure_ascii=False),
        }
        for tc, res in resultados
    ]
    mensagens = [*historico, assistant_msg, *tool_msgs]
    try:
        final = await llm_client.get_llm_client().gerar_resposta(mensagens)
        return final.texto
    except llm_client.LLMError:
        logger.error("LLM falhou no round-trip pós-tool")
        return None


async def processar_payload(payload: dict[str, Any]) -> None:
    """Ingere cada mensagem do payload do webhook (em background).

    Um erro inesperado em uma mensagem não derruba as demais (apenas é logado).
    A resposta em si pode sair aqui (áudio/crise/tipo sem texto) ou depois da
    janela de agrupamento (texto normal) — ver `ingerir_mensagem`.
    """
    for mensagem in extrair_mensagens(payload):
        try:
            await ingerir_mensagem(mensagem)
        except Exception:  # resiliência: nenhuma mensagem pode matar o worker
            logger.exception(
                f"Erro processando mensagem {mensagem.get('id')} "
                f"de {mascarar_telefone(mensagem.get('from'))}"
            )


async def ingerir_mensagem(mensagem: dict[str, Any]) -> None:
    """Persiste a mensagem e decide como responder, serializando por conversa.

    Sob o lock do número (Demanda 2): checa idempotência, cria/obtém a conversa
    (sem corrida) e persiste. Depois:
      - modo humano -> só persiste (a Thainá responde);
      - áudio -> escala na hora; tipo sem texto -> pede texto na hora;
      - texto de crise -> responde na hora (não espera a janela);
      - texto normal -> agenda o turno pra depois da janela de agrupamento,
        juntando a rajada numa resposta só.
    """
    numero = mensagem.get("from")
    # Toque num botão de resposta (call fria, confirmação do cadastro): entra na
    # conversa como se a pessoa tivesse digitado o rótulo. O botão só poupa a
    # digitação; quem decide o que fazer com "Tudo certo" continua sendo o turno.
    toque = whatsapp_client.toque_em_botao(mensagem)
    if toque is not None:
        mensagem = {**mensagem, "type": "text", "text": {"body": toque[1]}}
    tipo = mensagem.get("type")
    wamid = mensagem.get("id")
    if not numero:
        return

    # Terapeuta que o Hamilton reconhece pelo telefone: este número é o mesmo
    # que atende pacientes, e sem isto o LLM faria triagem e cadastraria o
    # terapeuta como lead. Desde a Demanda G a mensagem dele é GRAVADA como a de
    # qualquer conversa (aba Terapeutas); quem responde é `_responder_a_terapeuta`.
    # `_tratar_como_terapeuta` marca a conversa que já existia e só devolve
    # False para quem foi marcado à mão como paciente.
    #
    # Modo teste (`numeros_modo_teste`): a equipe testando o fluxo de paciente
    # pelo próprio celular. Nem pergunta ao Hamilton. Vale SÓ para os números da
    # lista: como interruptor geral, desmarcava todo terapeuta que respondia a um
    # lembrete e a Sofia o tratava como lead (caso da Amanda, 23/11/2026).
    modo_teste = contato.em_modo_teste(numero)
    terapeuta_reconhecido = (
        not modo_teste
        and await lembretes_terapeutas.eh_terapeuta(numero)
        and await _tratar_como_terapeuta(numero)
    )

    async with serializacao.lock_da_conversa(numero):
        async with async_session() as session:
            if await conversation.mensagem_ja_processada(session, wamid):
                # Demanda 1: reentrega/duplicata é descartada e registrada.
                logger.info("Mensagem %s já processada, duplicata descartada", wamid)
                return

            # Nono dígito: a conversa criada pela equipe com "55DD9..." recebe a
            # resposta de "55DD..." (e vice-versa). Ver services/inicio_contato.py.
            await inicio_contato.reconciliar_numero(session, numero)
            conversa = await conversation.obter_ou_criar_conversa(session, numero)
            if terapeuta_reconhecido and not conversa.eh_terapeuta:
                # Conversa que acabou de nascer (a que já existia foi marcada
                # por `_tratar_como_terapeuta`, antes do lock).
                conversa.eh_terapeuta = True
                conversa.contato_conferido_por = contato.HAMILTON
            if modo_teste and conversa.eh_terapeuta and (
                conversa.contato_conferido_por != contato.MANUAL
            ):
                # Marca do Hamilton sai, para a conversa seguir o fluxo de paciente
                # inteiro (pedido de encaminhamento, lista do painel). Fica
                # `HAMILTON` como conferente: a conferência do cron não mexe, e
                # `ao_reconhecer` remarca na próxima mensagem com o modo desligado.
                # Marca feita à mão é decisão de gente e não é desfeita.
                conversa.eh_terapeuta = False
                logger.info("Modo teste: conversa %s atendida como paciente", conversa.id)

            # Mensagem nova reativa a conversa no painel: arquivada é estado da
            # lista, não do atendimento. O commit da ingestão persiste.
            if conversa.arquivada_em is not None:
                conversa.arquivada_em = None
                logger.info("Conversa %s desarquivada por mensagem nova do paciente", conversa.id)

            # Áudio com transcrição ligada: baixa e transcreve; o áudio passa a
            # valer como uma mensagem de texto (a transcrição). Se falhar (ou
            # estiver desligada), mantém o comportamento de áudio (escala).
            texto_transcrito = None
            if tipo == "audio" and config_negocio.valor("transcrever_audio"):
                texto_transcrito = await _transcrever_audio_msg(mensagem)

            if texto_transcrito:
                await conversation.registrar_mensagem_recebida(
                    session,
                    conversa,
                    tipo="audio",
                    texto=texto_transcrito,
                    whatsapp_message_id=wamid,
                )
                texto, tipo_efetivo = texto_transcrito, "text"
            else:
                texto = await _persistir_recebida(session, conversa, tipo, wamid, mensagem)
                tipo_efetivo = tipo

            sofia2 = contato.na_lista(numero, "numeros_sofia2")
            if sofia2:
                # A última mensagem da pessoa: a busca de lembretes (`agendador.vencidos`)
                # e a ordem do funil no painel.
                estado = await estado_sofia2.obter_ou_criar(session, conversa.id)
                estado.ultima_mensagem_em = relogio_sofia2.agora()

            # Presença humana (UX): marca lida e, se o bot responde, "digitando…".
            if config_negocio.valor("simular_digitacao"):
                await whatsapp_client.marcar_como_lida(
                    wamid,
                    com_digitacao=(conversa.modo != "humano" and not conversa.eh_terapeuta),
                )
            await session.commit()
            push.disparar(conversa.id)

            # 1ª resposta a um contato que a equipe iniciou pelo painel: escalada
            # + alerta. A conversa já está em modo humano (iniciar = assumir), e
            # o aviso de "a equipe vai retornar" já conta como dado.
            await inicio_contato.registrar_resposta(session, conversa)

            # Recado da equipe que não coube na proposta (janela fechada): a
            # pessoa escreveu ou tocou, a janela abriu, e ele sai antes de tudo.
            if not conversa.eh_terapeuta:
                await encaminhamento.entregar_recado_pendente(session, conversa)

            # Resposta à proposta de horário do encaminhamento. Fura o modo
            # humano pelo mesmo motivo da pesquisa e da cobrança: foi a Sofia
            # quem perguntou (pelo template), e sem isto o "Pode ser" de quem
            # está com a Thainá seria ignorado.

            botao_proposta = encaminhamento.botao_da_mensagem(mensagem, "prop_")
            if botao_proposta:
                resposta = await encaminhamento.tratar_botao_paciente(
                    session, conversa, *botao_proposta
                )
                await session.commit()
                await _enviar_em_bolhas(session, conversa, numero, resposta)
                return

            # Botão de pendência da equipe (`pend:<id>:<botão>`) da Sofia-2: de
            # template (`button.payload`) ou dentro da janela (id do botão).
            codigo = toque[0] if toque else (mensagem.get("button") or {}).get("payload")
            if await _toque_da_equipe_sofia2(session, conversa, numero, codigo):
                return

            # Conversa marcada como de terapeuta (ver services/contato.py): a
            # mensagem fica guardada, mas a Sofia não faz triagem nem cadastro.
            # Vem antes dos portões de paciente (áudio e anexo abririam escalada),
            # mas DEPOIS do botão da proposta de horário: se a equipe mandou uma
            # proposta para este número, a resposta não pode cair no vazio.
            if conversa.eh_terapeuta:
                await _responder_a_terapeuta(session, conversa, mensagem)
                return

            # Ação de terapeuta numa conversa de paciente: o aceite do
            # encaminhamento, o motivo de uma recusa e (no modo teste) o botão do
            # lembrete. Acontece quando o terapeuta está sendo atendido como
            # paciente — modo teste, ou marcado à mão como paciente —, e sem isto
            # o "Aceito" dele cairia em "me manda por texto" e o vínculo não
            # seria gravado no Hamilton.
            if await _acao_de_terapeuta_em_conversa_de_paciente(
                session, conversa, mensagem, modo_teste
            ):
                return

            # Modo humano: a Thainá responde pelo painel. A Sofia não conversa
            # mais, mas avisa UMA vez que a equipe já foi acionada — antes o
            # paciente escrevia no vazio até alguém abrir o painel.
            #
            # EXCEÇÃO: pesquisa e cobrança em curso furam o portão. As duas são
            # iniciadas pelo cron, que fala com o paciente sem passar por aqui —
            # sem a exceção a Sofia perguntaria e depois ignoraria a resposta.
            # A primeira sessão é lançada dias depois de acontecer, então
            # atropelar a Thainá em tempo real é improvável; e o `modo` NÃO é
            # alterado, então a escalada aberta continua valendo pra ela no painel.
            # Decisão do Paulo, contra a recomendação de abrir exceção pra
            # `gratuidade`/`preco`/`crise`: o caso de borda se resolve pela pessoa
            # reagir e a Sofia escalar de novo (por isso os dois modos têm a tool
            # de escalada). Risco registrado em docs/historico/01-EM-ANDAMENTO.md.
            # O convite da cobrança (janela fechada) também fura: a resposta a
            # ele é a hora de cobrar (ver `cobranca.comecar_pela_resposta`).
            if conversa.modo == "humano" and not (
                pesquisa.em_pesquisa(conversa)
                or cobranca.em_cobranca(conversa)
                or cobranca.convite_pendente(conversa)
                or pesquisa.convite_pendente(conversa)
            ):
                await _avisar_escalada_uma_vez(session, conversa, numero)
                return

            if tipo_efetivo == "audio":
                # Áudio sem transcrição (desligada ou falhou): escala pra Thainá.
                await escalation.registrar_escalada(session, conversa, "audio_recebido")
                await escalation.alertar_thaina(session, conversa, "audio_recebido")
                await session.commit()
                await _enviar_em_bolhas(session, conversa, numero, AUDIO_RECEBIDO)
                return

            if tipo_efetivo in midia.TIPOS_SUPORTADOS and sofia2:
                # Sofia-2: com cobrança aberta o arquivo vai para a conferência no Asaas;
                # sem ela, para a coordenadora (`turno.receber_anexo`).
                await _anexo_sofia2(session, conversa, numero)
                return

            if tipo_efetivo in midia.TIPOS_SUPORTADOS:
                # A Sofia não lê o anexo: guarda (já feito) e chama a Thainá, que
                # abre no painel. Numa cobrança em curso o anexo é quase sempre o
                # comprovante do Pix — e é justamente por isso que a Sofia NÃO
                # responde nada além do texto fixo: confirmar "sua vaga está
                # garantida" ao receber uma imagem que ela não leu confirmaria
                # também um print errado ou um comprovante de R$ 5. Quem confere
                # e confirma é a Thainá.
                if cobranca.em_cobranca(conversa):
                    await cobranca.finalizar(session, conversa, "comprovante")
                await escalation.registrar_escalada(session, conversa, "anexo_recebido")
                await escalation.alertar_thaina(session, conversa, "anexo_recebido")
                await session.commit()
                await _enviar_em_bolhas(session, conversa, numero, ANEXO_RECEBIDO)
                return

            # Toque em botão de template que ninguém acima tratou (o "Pode falar"
            # dos convites de pesquisa, cobrança e início de contato): vale como
            # o rótulo digitado, já gravado por `_persistir_recebida`. Sem isto a
            # pessoa tocava no botão e ouvia "consigo ler só mensagens de texto".
            if tipo_efetivo == "button":
                rotulo = ((mensagem.get("button") or {}).get("text") or "").strip()
                if rotulo:
                    texto, tipo_efetivo = rotulo, "text"

            if tipo_efetivo != "text":
                await _enviar_em_bolhas(session, conversa, numero, PEDIR_TEXTO)
                return

            # Crise não espera a janela de agrupamento: responde na hora.
            if _contem_sinal_de_crise(texto):
                await _responder_turno(session, conversa, numero, crise=True)
                return

    # Texto normal: (re)agenda o turno pra depois da janela; a rajada reseta o
    # timer, então só a última mensagem dispara uma única resposta.
    serializacao.agendar(numero, config_negocio.valor("debounce_segundos"), _turno_agendado)


async def _tratar_como_terapeuta(numero: str) -> bool:
    """O Hamilton reconheceu o número. Marca a conversa que já existia com ele e
    diz se vale mesmo tratá-lo como terapeuta (ver `contato.ao_reconhecer`)."""
    try:
        async with async_session() as session:
            return await contato.ao_reconhecer(session, numero)
    except Exception:  # noqa: BLE001 — a marca é conveniência do painel
        # Sem banco, vale o que o Hamilton disse: o terapeuta recebe os balões
        # do lembrete como sempre, só a etiqueta fica para a próxima.
        logger.exception("Não consegui marcar a conversa de %s", mascarar_telefone(numero))
        return True


async def _responder_a_terapeuta(session, conversa, mensagem: dict[str, Any]) -> None:
    """O que a Sofia responde a uma conversa de terapeuta (a mensagem já foi gravada).

    - Aceito/Não aceito do aviso de encaminhamento: sempre, inclusive em modo
      humano — é o toque que grava o vínculo no Hamilton.
    - O motivo de uma recusa de encaminhamento: sempre (só casa logo depois dela).
    - Modo humano: mais nada. Alguém da equipe está falando com o terapeuta pelo
      painel, e "este número não lê respostas" no meio disso seria mentira.
    - Toque em botão do lembrete: os detalhes (balões do Hamilton).
    - Texto: a conversa de férias (`ferias.responder`), depois da mesma janela
      de agrupamento do paciente. Até 30/11/2026 era a resposta fixa.
    - O resto (áudio, imagem): a resposta fixa, no máximo uma por hora.
    """
    tipo = mensagem.get("type")
    wamid = mensagem.get("id")
    botao_encaminhamento = encaminhamento.botao_da_mensagem(mensagem, "enc_")
    if botao_encaminhamento:
        await encaminhamento.tratar_botao_terapeuta(session, conversa, wamid, *botao_encaminhamento)
        return
    if tipo == "text" and await encaminhamento.capturar_motivo(
        session, conversa, (mensagem.get("text") or {}).get("body")
    ):
        return
    if conversa.modo == "humano":
        return
    botao = mensagem.get("button") or {}
    codigo = botao.get("payload") or botao.get("text")
    if tipo == "button" and codigo:
        # "Ver" do aviso de pagamento pendente (services/sem_pagamento.py).
        conversa_paciente = sem_pagamento.codigo_do_botao(codigo)
        if conversa_paciente is not None:
            await sem_pagamento.responder_botao(session, conversa, conversa_paciente)
            return
        await lembretes_terapeutas.responder_botao(session, conversa, wamid, codigo)
        return
    if tipo == "text":
        serializacao.agendar(
            conversa.numero_whatsapp, config_negocio.valor("debounce_segundos"), _turno_agendado
        )
        return
    await lembretes_terapeutas.responder_terapeuta(session, conversa, wamid)


async def _acao_de_terapeuta_em_conversa_de_paciente(
    session, conversa, mensagem: dict[str, Any], modo_teste: bool
) -> bool:
    """Trata o que só um terapeuta manda, quando a conversa está como de paciente.

    Devolve se tratou. Os dois primeiros casos só casam com o que a Sofia mandou
    a um terapeuta (o botão `enc_` do aviso de encaminhamento e o texto logo
    depois de uma recusa), então valem sempre. O botão do lembrete pede uma
    consulta ao Hamilton e só é olhado no modo teste.
    """
    tipo = mensagem.get("type")
    wamid = mensagem.get("id")
    botao_encaminhamento = encaminhamento.botao_da_mensagem(mensagem, "enc_")
    if botao_encaminhamento:
        await encaminhamento.tratar_botao_terapeuta(session, conversa, wamid, *botao_encaminhamento)
        return True
    if tipo == "text" and await encaminhamento.capturar_motivo(
        session, conversa, (mensagem.get("text") or {}).get("body")
    ):
        return True
    if modo_teste and tipo == "button":
        botao = mensagem.get("button") or {}
        codigo = botao.get("payload") or botao.get("text")
        if codigo and await lembretes_terapeutas.eh_terapeuta(conversa.numero_whatsapp):
            await lembretes_terapeutas.responder_botao(session, conversa, wamid, codigo)
            return True
    return False


async def _avisar_escalada_uma_vez(session, conversa, numero: str) -> None:
    """Depois de escalar, responde UMA vez que a equipe já foi acionada.

    Escalar deixa a conversa com a Thainá e cala a Sofia — quem escrevia depois
    disso não recebia nada até alguém abrir o painel. O aviso é texto fixo, sem
    LLM: em modo humano a Sofia não pode retomar o fluxo nem escrever por cima
    de quem assumiu a conversa. Sai uma vez só, porque repetir "já te avisei que
    vão responder" a cada mensagem é pior que o silêncio.
    """
    if conversa.aviso_escalada_em is not None:
        return
    conversa.aviso_escalada_em = datetime.now(timezone.utc)
    await session.commit()
    await _enviar_em_bolhas(session, conversa, numero, escalation.AVISO_EM_ATENDIMENTO)


async def _transcrever_audio_msg(mensagem: dict[str, Any]) -> str | None:
    """Baixa e transcreve o áudio da mensagem. None se não der (aí o fluxo escala).

    Não loga o conteúdo transcrito (LGPD) — só o serviço de transcrição registra
    o tamanho.
    """
    media_id = (mensagem.get("audio") or {}).get("id")
    if not media_id:
        return None
    try:
        conteudo, mime = await whatsapp_client.baixar_midia(media_id)
        texto = await transcricao.transcrever_audio(conteudo, mime)
    except (whatsapp_client.WhatsAppError, transcricao.TranscricaoError):
        logger.error("Falha ao baixar/transcrever áudio %s; vai escalar pra Thainá", media_id)
        return None
    return texto or None


async def _persistir_recebida(session, conversa, tipo, wamid, mensagem) -> str | None:
    """Persiste a mensagem recebida e devolve o texto (só faz sentido p/ texto).

    Imagem e documento: além da mensagem, baixa e guarda o anexo (a URL da Meta
    expira em minutos). Se o download falhar, a mensagem fica registrada mesmo
    assim — a Thainá vê que veio algo e pede de novo ao paciente.
    """
    if tipo == "text":
        texto = mensagem.get("text", {}).get("body", "")
        await conversation.registrar_mensagem_recebida(
            session, conversa, tipo="texto", texto=texto, whatsapp_message_id=wamid
        )
        return texto
    if tipo == "audio":
        await conversation.registrar_mensagem_recebida(
            session, conversa, tipo="audio", texto="[áudio recebido]", whatsapp_message_id=wamid
        )
        return None
    if tipo in midia.TIPOS_SUPORTADOS:
        registro = await conversation.registrar_mensagem_recebida(
            session, conversa, tipo=tipo, texto=midia.ROTULOS[tipo], whatsapp_message_id=wamid
        )
        try:
            await midia.baixar_e_guardar(session, registro, mensagem)
        except midia.MidiaError as exc:
            logger.error("Não consegui guardar o anexo da conversa %s: %s", conversa.id, exc)
        return None
    # Toque em botão de template: guarda o rótulo ("Pode ser"), senão o
    # histórico do painel mostraria uma mensagem vazia.
    rotulo = (mensagem.get("button") or {}).get("text") if tipo == "button" else None
    await conversation.registrar_mensagem_recebida(
        session, conversa, tipo=tipo, texto=rotulo, whatsapp_message_id=wamid
    )
    return None


async def _turno_agendado(numero: str) -> None:
    """Processa o turno da conversa após a janela de agrupamento (sob o lock)."""
    async with serializacao.lock_da_conversa(numero):
        async with async_session() as session:
            conversa = await conversation.obter_conversa_por_numero(session, numero)
            if conversa is None:
                return
            # Conversa de terapeuta: o turno é o do pedido de férias (ver
            # services/ferias.py). Também cobre a conversa marcada como de
            # terapeuta enquanto o turno esperava a janela. Em modo humano alguém
            # da equipe está falando com ele: a Sofia fica quieta. Nos números da
            # Sofia-2 quem responde é o modo equipe dela (que trata as férias também).
            if conversa.eh_terapeuta and not contato.na_lista(numero, "numeros_sofia2"):
                if conversa.modo != "humano":
                    await ferias.responder(session, conversa, numero)
                return
            # Pode ter virado modo humano (ex.: áudio no meio da rajada): não
            # responde — salvo pesquisa/cobrança em curso ou convite da cobrança,
            # mesma exceção do portão em `ingerir_mensagem`.
            if conversa.modo == "humano" and not (
                pesquisa.em_pesquisa(conversa)
                or cobranca.em_cobranca(conversa)
                or cobranca.convite_pendente(conversa)
                or pesquisa.convite_pendente(conversa)
            ):
                return
            await _responder_turno(session, conversa, numero)


async def _responder_turno(session, conversa, numero: str, crise: bool = False) -> None:
    """Gera a resposta do bot (uma chamada ao LLM) e envia em bolhas."""
    # Pesquisa de satisfação em curso: a conversa roda com o prompt da pesquisa,
    # não com o de acolhimento. A pessoa já é paciente — retomar o fluxo de
    # qualificação e cadastro aqui seria absurdo pra ela.
    if pesquisa.em_pesquisa(conversa):
        await pesquisa.responder(session, conversa, numero)
        return

    # Cobrança em curso: mesmo raciocínio. Sem isso, "consigo pagar semana que
    # vem?" cairia no prompt de acolhimento — um roteiro de qualificação de lead
    # novo, que ainda por cima tem `oferecer_desconto` disponível. Negociar preço
    # automaticamente com quem está em dificuldade financeira é exatamente o que
    # os prompts proíbem.
    if cobranca.em_cobranca(conversa):
        await cobranca.responder(session, conversa, numero)
        return

    # Respondeu ao convite da cobrança (mandado com a janela fechada): é agora
    # que a cobrança começa, com a janela aberta. Crise nunca vira cobrança: a
    # cobrança automática desiste e a conversa segue para a escalada de sempre.
    # Se não der para cobrar e a conversa for da equipe (modo humano), ela só
    # passou pelo portão por causa do convite: volta ao aviso de sempre.
    # Mesmo caminho para o convite da pesquisa, que vem antes da cobrança.
    if pesquisa.convite_pendente(conversa):
        if crise:
            await pesquisa.desistir_do_convite(session, conversa)
        elif await pesquisa.comecar_pela_resposta(session, conversa):
            return
        if conversa.modo == "humano" and not cobranca.convite_pendente(conversa):
            await _avisar_escalada_uma_vez(session, conversa, numero)
            return

    if cobranca.convite_pendente(conversa):
        if crise:
            await cobranca.desistir_do_convite(session, conversa, "escalada")
        elif await cobranca.comecar_pela_resposta(session, conversa):
            return
        if conversa.modo == "humano":
            await _avisar_escalada_uma_vez(session, conversa, numero)
            return

    if contato.na_lista(numero, "numeros_sofia2"):
        await _responder_sofia2(session, conversa, numero, crise)
    else:
        await _responder_sofia_atual(session, conversa, numero)


async def _responder_sofia_atual(session, conversa, numero: str) -> None:
    """Turno da Sofia de hoje: uma chamada ao LLM e o envio em bolhas."""
    resposta = await processar_turno_bot(session, conversa)
    await session.commit()
    if resposta is not None:  # None: ex. round-trip pós-tool sem fala final
        botoes = BOTOES_CONFIRMACAO if getattr(conversa, "_confirmar_com_botoes", False) else None
        await _enviar_em_bolhas(session, conversa, numero, resposta, botoes=botoes)

    # ORS de linha de base, emendado no cadastro: a Sofia confirma o cadastro e,
    # na mensagem seguinte, convida pra pesquisa de entrada. Vem DEPOIS do envio
    # pra não misturar a confirmação com o convite, e é aqui — e não no cron —
    # porque é o único momento em que a pessoa está com o celular na mão, a
    # janela de 24h da Meta está aberta e ela ainda não teve a primeira sessão.
    # `iniciar_entrada` decide sozinha se cabe (terapia, cadastro novo, etc.).
    if getattr(conversa, "_cadastro_novo_neste_turno", False):
        conversa._cadastro_novo_neste_turno = False
        await pesquisa.iniciar_entrada(session, conversa)


async def _responder_sofia2(session, conversa, numero: str, crise: bool = False) -> None:
    """Turno da Sofia nova, só para os celulares de teste (`numeros_sofia2`)."""
    ctx = Contexto(
        session=session,
        conversa=conversa,
        estado=await estado_sofia2.obter_ou_criar(session, conversa.id),
        hamilton=hamilton_client.get_hamilton_client(),
    )
    falas = await turno.responder(ctx, llm_client.get_llm_client(), crise)
    await session.commit()
    await enviar_falas_sofia2(session, conversa, numero, falas)


async def _anexo_sofia2(session, conversa, numero: str) -> None:
    ctx = Contexto(
        session=session,
        conversa=conversa,
        estado=await estado_sofia2.obter_ou_criar(session, conversa.id),
        hamilton=hamilton_client.get_hamilton_client(),
    )
    falas = await turno.receber_anexo(ctx, llm_client.get_llm_client())
    await session.commit()
    await enviar_falas_sofia2(session, conversa, numero, falas)


async def enviar_falas_sofia2(session, conversa, numero: str, falas) -> None:
    """Falas da Sofia-2: texto (com botões) em bolhas, ou foto (`Imagem`)."""
    for texto, botoes in falas:
        if isinstance(texto, Imagem):
            await whatsapp_client.enviar_midia(numero, texto.media_id, "image")
        else:
            await _enviar_em_bolhas(session, conversa, numero, texto, botoes=botoes)


async def _toque_da_equipe_sofia2(session, conversa, numero: str, codigo) -> bool:
    """Toque num botão de pendência numa conversa da Sofia-2 no modo equipe: o efeito de
    `modo_equipe.tocar` e as falas dele. False se não é o caso (segue o caminho de sempre)."""
    if not (
        isinstance(codigo, str)
        and codigo.startswith(f"{modo_equipe.PREFIXO_PAYLOAD}:")
        and contato.na_lista(numero, "numeros_sofia2")
    ):
        return False
    estado = await estado_sofia2.obter_ou_criar(session, conversa.id)
    if estado.modo != "equipe":
        return False
    ctx = Contexto(
        session=session,
        conversa=conversa,
        estado=estado,
        hamilton=hamilton_client.get_hamilton_client(),
    )
    efeito = await modo_equipe.tocar(ctx, codigo)
    if efeito is None:
        return False
    falas = await turno.aplicar_efeito(ctx, efeito, "tocar", llm_client.get_llm_client())
    await session.commit()
    await enviar_falas_sofia2(session, conversa, numero, falas)
    return True


async def _enviar_bolha(numero: str, bolha: str, botoes) -> dict:
    """Uma bolha, com botões se couber. Botão recusado pela API não pode custar a
    mensagem: cai pro texto puro, que é o que sairia sem eles."""
    if whatsapp_client.cabe_em_botoes(bolha, botoes):
        try:
            return await whatsapp_client.enviar_botoes(numero, bolha, botoes)
        except whatsapp_client.WhatsAppError:
            logger.warning("Botões recusados para %s; envio como texto", mascarar_telefone(numero))
    return await whatsapp_client.enviar_texto(numero, bolha)


async def _enviar_em_bolhas(
    session, conversa, numero: str, resposta: str, botoes: list[tuple[str, str]] | None = None
) -> None:
    """Quebra a resposta em bolhas curtas e envia em ordem, persistindo cada uma.

    Sanitiza antes de tudo: este é o único ponto por onde a fala do bot sai, então
    é aqui que a rede de proteção fica (ver `saida.limpar` e o P0 do docs/historico/99-backlog-entregue.md).
    Se uma bolha falhar, pára (não adianta mandar o resto fora de ordem).

    `botoes`: botões de resposta que acompanham a ÚLTIMA bolha, que é onde fica a
    pergunta (ver `whatsapp_client.enviar_botoes`).
    """
    resposta = saida.limpar(resposta)
    # A Sofia não diz o nome de ninguém da equipe (ver `saida.sem_nome_da_equipe`).
    # Fora da pesquisa e da cobrança: ali a fala cita o TERAPEUTA da pessoa pelo
    # nome (ele vem do Hamilton), e uma terapeuta chamada Thainá viraria "a
    # coordenadora".
    if not (pesquisa.em_pesquisa(conversa) or cobranca.em_cobranca(conversa)):
        resposta = saida.sem_nome_da_equipe(
            resposta, (conversa.dados_coletados or {}).get("nome_completo")
        )
    if not resposta:
        return
    bolhas = whatsapp_client.dividir_em_bolhas(resposta)
    for i, bolha in enumerate(bolhas):
        if config_negocio.valor("simular_digitacao"):
            await asyncio.sleep(whatsapp_client.intervalo_digitacao(bolha))
        try:
            envio = await _enviar_bolha(numero, bolha, botoes if i == len(bolhas) - 1 else None)
        except whatsapp_client.WhatsAppError:
            logger.error(f"Não consegui responder ao número {mascarar_telefone(numero)}")
            break
        # Guarda o wamid da nossa própria fala: é o que permite a Thainá citá-la
        # depois no painel (reply).
        await conversation.registrar_mensagem_enviada(
            session,
            conversa,
            texto=bolha,
            whatsapp_message_id=whatsapp_client.id_da_resposta(envio),
        )
        await session.commit()


def verify_signature(body: bytes, x_hub_signature: str) -> bool:
    """Verifica assinatura HMAC SHA256 do webhook Meta

    Args:
        body: Request body em bytes
        x_hub_signature: Header X-Hub-Signature-256 (formato: sha256=...)

    Returns:
        True se assinatura é válida, False caso contrário
    """
    if not x_hub_signature:
        return False

    # Remover prefixo "sha256=" se estiver presente
    if x_hub_signature.startswith("sha256="):
        signature = x_hub_signature[7:]
    else:
        signature = x_hub_signature

    # Calcular HMAC esperado
    expected = hmac.new(
        settings.whatsapp_app_secret.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()

    # Comparação timing-safe
    return hmac.compare_digest(signature, expected)
