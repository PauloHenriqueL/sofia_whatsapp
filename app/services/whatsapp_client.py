"""Cliente da WhatsApp Business Cloud API (Meta).

Wrapper fino sobre os endpoints de envio da Cloud API. Usa httpx async.

Docs: https://developers.facebook.com/docs/whatsapp/cloud-api
"""

import logging
import re
import uuid
from typing import Any

import httpx

from app.config import settings
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)

# v23.0+: versão em que o indicador de "digitando…" (typing_indicator) é
# suportado pela Cloud API. Em versões antigas (v18) o campo era ignorado.
GRAPH_API_VERSION = "v23.0"
GRAPH_API_BASE = f"https://graph.facebook.com/{GRAPH_API_VERSION}"

# Máximo de bolhas (mensagens) por turno, pra não floodar o paciente. O excedente
# é redistribuído entre as bolhas menores, não empilhado na última. Ver
# `dividir_em_bolhas`.
#
# Eram 5 até 27/11/2026. O roteiro pede duas bolhas por resposta (três quando a
# pessoa pede a explicação completa), e o modelo, com o roteiro já dizendo isso,
# mandou quatro em duas das quatro conversas do laboratório: "me manda, por
# favor:" num balão e a lista em outro. O teto do roteiro passou a valer aqui.
MAX_BOLHAS = 3

# Ritmo das bolhas: simula ~25 caracteres "digitados" por segundo, entre 0,8s e
# 4s por bolha, pra a conversa não chegar instantânea (parecer um humano digitando).
CHARS_POR_SEGUNDO = 25
PAUSA_MIN_S = 0.8
PAUSA_MAX_S = 4.0


class WhatsAppError(Exception):
    """Erro ao chamar a Cloud API da Meta."""


def dividir_em_bolhas(texto: str | None, max_bolhas: int = MAX_BOLHAS) -> list[str]:
    """Quebra a resposta da Sofia em bolhas (mensagens) do WhatsApp.

    A Sofia separa ideias com linha em branco; cada bloco vira uma mensagem, pra
    a conversa parecer um papo e não um textão. Resposta curta (um bloco só) sai
    como bolha única, sem fragmentar à toa.

    Acima de `max_bolhas`, junta os **vizinhos mais curtos** até caber. Antes o
    excedente era todo concatenado na última bolha, o que produzia exatamente o
    que o teto queria evitar: no laboratório, TODAS as bolhas gigantes (677, 587,
    542, 511 caracteres) eram a última do lote, ao lado de bolhas de 12 e 18. O
    teto existe pra não floodar, não pra criar um paredão no fim.
    """
    if not texto:
        return []
    blocos = [b.strip() for b in re.split(r"\n\s*\n", texto.strip()) if b.strip()]
    while len(blocos) > max_bolhas:
        # Par adjacente de menor soma: funde onde menos dói, e não sempre no fim.
        i = min(range(len(blocos) - 1), key=lambda j: len(blocos[j]) + len(blocos[j + 1]))
        blocos[i : i + 2] = ["\n\n".join(blocos[i : i + 2])]
    return blocos


def intervalo_digitacao(texto: str | None) -> float:
    """Segundos pra 'digitar' uma bolha, simulando ritmo humano (entre min e max)."""
    segundos = len(texto or "") / CHARS_POR_SEGUNDO
    return max(PAUSA_MIN_S, min(segundos, PAUSA_MAX_S))


async def marcar_como_lida(message_id: str | None, com_digitacao: bool = False) -> None:
    """Marca a mensagem recebida como lida (tique azul) e, se pedido, mostra
    'digitando…' pro paciente.

    Best-effort: é só UX, então falha aqui (rede, versão da API sem suporte a
    typing) nunca derruba a resposta. O indicador de digitação vai junto do read
    receipt; se a API rejeitar, cai pra um read receipt simples.
    """
    if not message_id:
        return
    base = {"messaging_product": "whatsapp", "status": "read", "message_id": message_id}
    try:
        payload = {**base, "typing_indicator": {"type": "text"}} if com_digitacao else base
        await _enviar(payload, descricao=f"read receipt {message_id}")
    except WhatsAppError:
        if not com_digitacao:
            return
        try:  # typing pode não ser suportado na versão da API; tenta só o read
            await _enviar(base, descricao=f"read receipt {message_id}")
        except WhatsAppError:
            pass


def id_da_resposta(resposta: Any) -> str | None:
    """Extrai o wamid da mensagem que acabamos de enviar (pra citar depois).

    Defensivo de propósito: o retorno vem da Meta, e só um `str` pode ir pro
    banco (a coluna tem índice único). Formato inesperado vira None, e a mensagem
    fica sem wamid — perde-se a possibilidade de citá-la, nada mais.
    """
    if not isinstance(resposta, dict):
        return None
    mensagens = resposta.get("messages")
    if not isinstance(mensagens, list) or not mensagens:
        return None
    primeira = mensagens[0]
    wamid = primeira.get("id") if isinstance(primeira, dict) else None
    return wamid if isinstance(wamid, str) else None


def _citar(payload: dict[str, Any], responder_a: str | None) -> dict[str, Any]:
    """Adiciona o `context` que faz a mensagem virar resposta a outra (reply).

    É o mesmo "responder" do app do WhatsApp: a mensagem citada aparece acima.
    `responder_a` é o wamid da mensagem citada; se for None, nada muda.
    """
    if responder_a:
        payload["context"] = {"message_id": responder_a}
    return payload


async def enviar_texto(
    numero: str, texto: str, responder_a: str | None = None, sigiloso: bool = False
) -> dict[str, Any]:
    """Envia uma mensagem de texto livre para um número.

    Só funciona dentro da janela de 24h da última mensagem do paciente.
    Fora dela, é preciso usar template (ver enviar_template).

    Args:
        numero: Número do destinatário no formato internacional (ex: 5531999998888).
        texto: Corpo da mensagem.
        responder_a: wamid da mensagem citada (reply), ou None pra mensagem solta.
        sigiloso: o log do dry run não registra nem o começo do texto (ex.: os
            balões dos lembretes dos terapeutas, que levam nome de paciente).

    Returns:
        Resposta JSON da Cloud API (contém o ID da mensagem enviada).

    Raises:
        WhatsAppError: Se a API retornar erro ou a chamada falhar.
    """
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": numero,
        "type": "text",
        "text": {"body": texto},
    }
    return await _enviar(
        _citar(payload, responder_a),
        descricao=f"texto para {mascarar_telefone(numero)}",
        sigiloso=sigiloso,
    )


# Limites da Cloud API para mensagem com botões de resposta.
MAX_BOTOES = 3
MAX_TITULO_BOTAO = 20
MAX_CORPO_COM_BOTOES = 1024


def cabe_em_botoes(texto: str, botoes: list[tuple[str, str]] | None) -> bool:
    """A mensagem pode sair com botões? Senão quem chama manda texto puro."""
    return bool(
        botoes
        and texto
        and len(texto) <= MAX_CORPO_COM_BOTOES
        and len(botoes) <= MAX_BOTOES
        and all(codigo and 0 < len(titulo) <= MAX_TITULO_BOTAO for codigo, titulo in botoes)
    )


async def enviar_botoes(
    numero: str, texto: str, botoes: list[tuple[str, str]], responder_a: str | None = None
) -> dict[str, Any]:
    """Envia texto com até 3 botões de resposta (`[(código, rótulo)]`).

    Não precisa de template aprovado: é mensagem livre, e por isso só sai dentro
    da janela de 24h, como `enviar_texto`. O toque volta no webhook como
    `interactive.button_reply`, com o código e o rótulo.

    Raises:
        WhatsAppError: limites da API estourados, ou a chamada falhou.
    """
    if not cabe_em_botoes(texto, botoes):
        raise WhatsAppError("mensagem com botões fora dos limites da Cloud API")
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": numero,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": texto},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": codigo, "title": titulo}}
                    for codigo, titulo in botoes
                ]
            },
        },
    }
    return await _enviar(
        _citar(payload, responder_a), descricao=f"botões para {mascarar_telefone(numero)}"
    )


def toque_em_botao(mensagem: dict[str, Any]) -> tuple[str, str] | None:
    """`(código, rótulo)` do botão de resposta tocado nesta mensagem do webhook.

    Só os botões de `enviar_botoes` (`type: interactive`). O toque em botão de
    TEMPLATE chega como `type: button` e tem tratamento próprio (encaminhamento,
    lembretes).
    """
    if mensagem.get("type") != "interactive":
        return None
    interativo = mensagem.get("interactive") or {}
    resposta = interativo.get("button_reply") if isinstance(interativo, dict) else None
    if not isinstance(resposta, dict):
        return None
    codigo, titulo = resposta.get("id"), resposta.get("title")
    if not isinstance(codigo, str) or not isinstance(titulo, str) or not titulo.strip():
        return None
    return codigo, titulo.strip()


async def subir_midia(conteudo: bytes, mime: str, nome: str) -> str:
    """Sobe um arquivo pra Cloud API e devolve o `media_id` (válido por 30 dias).

    Passo obrigatório antes de enviar imagem/documento: a Meta não aceita bytes
    inline no /messages, só um id de mídia já hospedada por ela.

    Raises:
        WhatsAppError: se o upload falhar.
    """
    if settings.envio_whatsapp_bloqueado:
        # `_enviar` não cobre este: o upload de mídia tem endpoint próprio.
        logger.warning("[DRY RUN] mídia NÃO subida (mime=%s, bytes=%d)", mime, len(conteudo))
        return f"dryrun-media-{abs(hash(conteudo)):016x}"

    url = f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/media"
    headers = {"Authorization": f"Bearer {settings.whatsapp_token}"}
    dados = {"messaging_product": "whatsapp", "type": mime}
    arquivos = {"file": (nome, conteudo, mime)}
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resposta = await client.post(url, data=dados, files=arquivos, headers=headers)
    except httpx.HTTPError as exc:
        logger.error(f"Falha de rede ao subir mídia ({mime}): {exc}")
        raise WhatsAppError("falha de rede ao subir mídia") from exc

    if resposta.status_code >= 400:
        logger.error(f"Cloud API {resposta.status_code} ao subir mídia: {resposta.text}")
        raise WhatsAppError(f"Cloud API erro {resposta.status_code} ao subir mídia")

    media_id = resposta.json().get("id")
    if not isinstance(media_id, str) or not media_id:
        raise WhatsAppError("upload de mídia não devolveu id")
    logger.info("Mídia enviada à Meta (mime=%s, bytes=%d)", mime, len(conteudo))
    return media_id


async def enviar_midia(
    numero: str,
    media_id: str,
    tipo: str,
    legenda: str | None = None,
    nome: str | None = None,
    responder_a: str | None = None,
) -> dict[str, Any]:
    """Envia imagem ou documento já hospedado na Meta (ver `subir_midia`).

    Args:
        tipo: "image" ou "document".
        legenda: texto que acompanha o anexo (opcional).
        nome: nome do arquivo mostrado ao paciente (só documento).
    """
    if tipo not in ("image", "document"):
        raise WhatsAppError(f"tipo de mídia não suportado: {tipo}")

    corpo: dict[str, Any] = {"id": media_id}
    if legenda:
        corpo["caption"] = legenda
    if tipo == "document" and nome:
        corpo["filename"] = nome

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": numero,
        "type": tipo,
        tipo: corpo,
    }
    return await _enviar(
        _citar(payload, responder_a), descricao=f"{tipo} para {mascarar_telefone(numero)}"
    )


async def enviar_template(
    numero: str,
    template_name: str,
    parametros: list[str] | None = None,
    language_code: str = "pt_BR",
    botoes: list[str] | None = None,
    link: str | None = None,
) -> dict[str, Any]:
    """Envia uma mensagem de template aprovado.

    Usado para alertar a Thainá (template `alerta_thaina`) ou para iniciar
    conversa fora da janela de 24h.

    Args:
        numero: Número do destinatário no formato internacional.
        template_name: Nome do template aprovado na Meta.
        parametros: Valores para os placeholders {{1}}, {{2}}... do corpo.
        language_code: Código do idioma do template.
        botoes: payloads dos botões de resposta rápida, na ordem dos botões do
            template. É o que volta no webhook (`button.payload`) quando a
            pessoa toca: um código nosso em vez do rótulo, que é só texto.
        link: o fim da URL do botão de link do template, que vem depois dos
            de resposta rápida (ex.: `pix_do_mes`).

    Returns:
        Resposta JSON da Cloud API.

    Raises:
        WhatsAppError: Se a API retornar erro ou a chamada falhar.
    """
    template: dict[str, Any] = {
        "name": template_name,
        "language": {"code": language_code},
    }
    componentes: list[dict[str, Any]] = []
    if parametros:
        componentes.append(
            {
                "type": "body",
                "parameters": [{"type": "text", "text": p} for p in parametros],
            }
        )
    for indice, codigo in enumerate(botoes or []):
        componentes.append(
            {
                "type": "button",
                "sub_type": "quick_reply",
                "index": str(indice),
                "parameters": [{"type": "payload", "payload": codigo}],
            }
        )
    if link:
        componentes.append(
            {
                "type": "button",
                "sub_type": "url",
                "index": str(len(botoes or [])),
                "parameters": [{"type": "text", "text": link}],
            }
        )
    if componentes:
        template["components"] = componentes

    payload = {
        "messaging_product": "whatsapp",
        "to": numero,
        "type": "template",
        "template": template,
    }
    return await _enviar(
        payload, descricao=f"template {template_name} para {mascarar_telefone(numero)}"
    )


async def baixar_midia(media_id: str) -> tuple[bytes, str]:
    """Baixa uma mídia recebida (ex.: áudio) da Cloud API.

    São dois passos: GET /{media_id} devolve uma URL temporária; um GET nessa URL
    (com o mesmo Bearer) traz os bytes. Retorna (conteúdo, mime_type).

    Raises:
        WhatsAppError: se qualquer passo falhar.
    """
    headers = {"Authorization": f"Bearer {settings.whatsapp_token}"}
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            info_resp = await client.get(f"{GRAPH_API_BASE}/{media_id}", headers=headers)
            if info_resp.status_code >= 400:
                raise WhatsAppError(
                    f"erro {info_resp.status_code} ao obter URL da mídia {media_id}"
                )
            info = info_resp.json()
            url = info.get("url")
            mime = info.get("mime_type", "audio/ogg")
            if not url:
                raise WhatsAppError(f"mídia {media_id} veio sem URL")
            bin_resp = await client.get(url, headers=headers)
            if bin_resp.status_code >= 400:
                raise WhatsAppError(f"erro {bin_resp.status_code} ao baixar a mídia {media_id}")
            return bin_resp.content, mime
    except httpx.HTTPError as exc:
        logger.error(f"Falha de rede ao baixar mídia {media_id}: {exc}")
        raise WhatsAppError(f"falha de rede ao baixar mídia {media_id}") from exc


def _resumo_dry_run(payload: dict[str, Any], sigiloso: bool = False) -> str:
    """O que teria sido enviado, sem o conteúdo da mensagem (LGPD).

    Em dry run o texto interessa pra quem está testando — e quem está testando é
    quem já vê a conversa inteira no painel. Mesmo assim, só o começo: log não é
    lugar de transcrição de conversa de saúde. `sigiloso` não registra nem isso:
    os balões dos lembretes dos terapeutas não passam pelo painel e levam nome
    de paciente.
    """
    tipo = payload.get("type") or payload.get("status") or "?"
    corpo = (payload.get("text") or {}).get("body") or ""
    if sigiloso:
        trecho = f"<{len(corpo)} caracteres omitidos>"
    else:
        trecho = corpo[:120] + ("…" if len(corpo) > 120 else "")
    return f"tipo={tipo} para={mascarar_telefone(payload.get('to'))} texto={trecho!r}"


async def _enviar(payload: dict[str, Any], descricao: str, sigiloso: bool = False) -> dict[str, Any]:
    """Faz o POST para o endpoint de mensagens da Cloud API."""
    if settings.envio_whatsapp_bloqueado:
        # Único choke point de envio: cobre texto, template, mídia e read receipt.
        logger.warning(
            "[DRY RUN] NÃO enviado (%s): %s", descricao, _resumo_dry_run(payload, sigiloso)
        )
        # Devolve um wamid falso, mas com a MESMA forma da resposta da Meta: o
        # resto do fluxo persiste esse id e o painel usa pra citar mensagem.
        # Aleatório, e não derivado do payload: `whatsapp_message_id` tem índice
        # único, e um id derivado do texto colide quando o bot repete a mesma
        # frase na conversa — o INSERT estoura e a conversa morre em dev.
        return {"messages": [{"id": f"dryrun.{uuid.uuid4().hex[:16]}"}]}

    url = f"{GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_token}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        logger.error(f"Falha de rede ao enviar {descricao}: {exc}")
        raise WhatsAppError(f"Falha de rede ao enviar {descricao}") from exc

    if response.status_code >= 400:
        logger.error(
            f"Cloud API retornou {response.status_code} ao enviar {descricao}: " f"{response.text}"
        )
        raise WhatsAppError(f"Cloud API erro {response.status_code} ao enviar {descricao}")

    data = response.json()
    logger.info(f"Enviado {descricao}: {data}")
    return data
