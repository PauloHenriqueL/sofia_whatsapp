"""Pix conferido pela coordenação: a Sofia avisa o terapeuta (22/12/2026).

Pedido da Thainá. O paciente manda o comprovante, ela confere e, na própria
tela da conversa, confirma o valor. O caminho:

1. **A coordenação confirma** no card "Pagamento no Pix". O valor vem preenchido
   com a mensalidade da pessoa e dá para corrigir. A Sofia não lê o comprovante:
   sem o clique, nada é avisado.
2. **A Sofia avisa o terapeuta**: quem pagou, quanto, e o pedido para registrar no
   Hamilton. Se ele não escreve há mais de 24h, sai o convite padrão e o aviso
   fica guardado até ele responder (mesmo caminho do parecer de férias).
3. **A cobrança dessa pessoa fecha** e o comprovante sai da fila Hoje.

Vale para qualquer mês, e não só para a 1ª mensalidade: cada confirmação entra
no histórico (`CHAVE_HISTORICO`, na conversa do paciente).
"""

import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa, Escalada
from app.services import (
    cobranca,
    contato,
    conversation,
    inicio_contato,
    sem_pagamento,
    whatsapp_client,
)

logger = logging.getLogger(__name__)

STATUS = "pix_confirmado"
CHAVE_HISTORICO = "pix_confirmados"  # conversa do paciente: [{valor, em, por, aviso}]
CHAVE_PENDENTES = "avisos_pix_pendentes"  # conversa do terapeuta: [texto]
CHAVE_CONVITE = "avisos_pix_convite_em"
VALOR_MAXIMO = Decimal("20000")
# Clique duplo ou página recarregada: o mesmo valor, logo em seguida, é engano.
REPETIDO = timedelta(minutes=10)
# Vários pagamentos no mesmo dia: um convite só, e os avisos saem juntos.
ESPERA_CONVITE = timedelta(hours=24)

# código -> (é erro?, texto na tela da conversa)
AVISOS = {
    "avisado": (False, "Pix confirmado. A Sofia avisou o terapeuta do valor e pediu para registrar no Hamilton."),
    "convite": (False, "Pix confirmado. O terapeuta não escreve há mais de 24h, então a Sofia mandou o convite "
                       "padrão: o aviso com o valor sai assim que ele responder."),
    "na_fila": (False, "Pix confirmado. O terapeuta já tem um convite da Sofia esperando resposta: este aviso "
                       "sai junto quando ele responder."),
    "sem_terapeuta": (True, "Pix confirmado, mas o terapeuta não foi avisado: a Sofia não sabe quem atende este "
                            "paciente. Avise à mão."),
    "erro": (True, "O aviso ao terapeuta não saiu, e por isso o Pix não foi confirmado. Tente de novo."),
    "valor": (True, "Não entendi o valor. Escreva só o número, como 200 ou 200,00."),
    "repetido": (True, "Este valor acabou de ser confirmado. O terapeuta não foi avisado de novo."),
}


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _data(texto) -> datetime | None:
    try:
        return datetime.fromisoformat(str(texto))
    except ValueError:
        return None


def ler_valor(texto: str | None) -> Decimal | None:
    """"200", "200,00", "R$ 1.200,50". `None` quando não dá para ter certeza."""
    limpo = re.sub(r"^R\$", "", (texto or "").strip(), flags=re.IGNORECASE).strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d{1,2})?|\d+(,\d{1,2})?", limpo):
        limpo = limpo.replace(".", "").replace(",", ".")
    elif not re.fullmatch(r"\d+\.\d{1,2}", limpo):
        return None
    try:
        valor = Decimal(limpo).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return valor if 0 < valor <= VALOR_MAXIMO else None


def em_reais(valor: Decimal) -> str:
    return f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def historico(conversa: Conversa) -> list[dict]:
    lista = (conversa.dados_coletados or {}).get(CHAVE_HISTORICO)
    return lista if isinstance(lista, list) else []


def para_tela(conversa: Conversa) -> dict | None:
    """O card da conversa. Só para paciente com ficha e que paga mensalidade."""
    if conversa.eh_terapeuta or not conversa.paciente_hamilton_id or cobranca.e_parceria(conversa):
        return None
    sugerido = cobranca.valor_mensal(conversa)
    return {
        "valor": em_reais(Decimal(sugerido)) if sugerido > 0 else "",
        "terapeuta": sem_pagamento.terapeuta_de(conversa).get("nome"),
        "historico": [{**h, "em": _data(h.get("em"))} for h in reversed(historico(conversa))],
    }


def texto_do_aviso(terapeuta: str | None, paciente: str, valor: Decimal) -> str:
    primeiro = (str(terapeuta or "").split() or [""])[0]
    saudacao = f"Oi, {primeiro}!" if primeiro else "Oi!"
    return (f"{saudacao} O Pix de {paciente}, no valor de R$ {em_reais(valor)}, foi conferido "
            "pela coordenação. Por favor, registre esse pagamento no Hamilton.")


async def confirmar(db: AsyncSession, conversa: Conversa, valor_digitado: str, usuario: str) -> str:
    """O clique da coordenação. Devolve um código de `AVISOS`."""
    valor = ler_valor(valor_digitado)
    if valor is None:
        return "valor"
    reais = em_reais(valor)
    if any(h.get("valor") == reais and (_data(h.get("em")) or _agora()) > _agora() - REPETIDO
           for h in historico(conversa)):
        return "repetido"

    # Pergunta sempre ao Hamilton: o paciente pode ter trocado de terapeuta, e o
    # guardado no encaminhamento mandaria o nome dele à pessoa errada. Hamilton
    # fora do ar: vale o guardado.
    await sem_pagamento._completar_terapeutas(
        db, [conversa], [{"conversa_id": conversa.id}])
    terapeuta = sem_pagamento.terapeuta_de(conversa)
    if terapeuta.get("telefone"):
        paciente = (conversa.dados_coletados or {}).get("nome_completo") or "seu paciente"
        aviso = await _avisar(db, terapeuta, texto_do_aviso(terapeuta.get("nome"), paciente, valor))
        if aviso == "erro":
            return "erro"
    else:
        aviso = "sem_terapeuta"

    agora = _agora()
    conversa.dados_coletados = {
        **(conversa.dados_coletados or {}),
        CHAVE_HISTORICO: [*historico(conversa), {
            "valor": reais, "em": agora.isoformat(), "por": usuario[:50], "aviso": aviso}],
    }
    if cobranca.em_cobranca(conversa):
        conversa.cobranca_encerrada_em = agora
    conversa.cobranca_status = STATUS
    conversa.cobranca_resolvida_em = conversa.cobranca_resolvida_em or agora
    await db.commit()
    await _tirar_da_fila(db, conversa, agora)
    logger.info("Pix confirmado na conversa %s (aviso: %s)", conversa.id, aviso)
    return aviso


async def _avisar(db: AsyncSession, terapeuta: dict, texto: str) -> str:
    destino = await contato.conversa_de_terapeuta(db, terapeuta["telefone"])
    dados = destino.dados_coletados or {}
    pendentes = list(dados.get(CHAVE_PENDENTES) or [])
    try:
        if inicio_contato.janela_aberta(await inicio_contato.janela_ate(db, destino)):
            await conversation.enviar_texto_e_registrar(db, destino, texto, sigiloso=True)
            return "avisado"
        convidado = _data(dados.get(CHAVE_CONVITE))
        if pendentes and convidado and convidado > _agora() - ESPERA_CONVITE:
            destino.dados_coletados = {**dados, CHAVE_PENDENTES: [*pendentes, texto]}
            await db.commit()
            return "na_fila"
        convites = inicio_contato.convites_disponiveis()
        if not convites:
            return "erro"
        convite = convites[0]
        nome = (str(terapeuta.get("nome") or "").split() or ["tudo bem"])[0]
        resposta = await whatsapp_client.enviar_template(
            destino.numero_whatsapp, convite.template, [nome] if convite.com_nome else None)
    except whatsapp_client.WhatsAppError as exc:
        logger.error("Aviso de Pix ao terapeuta (conversa %s) não saiu: %s", destino.id, exc)
        return "erro"
    await conversation.registrar_mensagem_enviada(
        db, destino, texto=convite.texto_no_painel(nome), tipo="template",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta))
    destino.dados_coletados = {
        **dados, CHAVE_PENDENTES: [*pendentes, texto], CHAVE_CONVITE: _agora().isoformat()}
    await db.commit()
    return "convite"


async def entregar_pendentes(db: AsyncSession, conversa: Conversa) -> bool:
    """O terapeuta escreveu: a janela abriu e os avisos guardados saem.

    Cada um só deixa a lista depois de sair: falha no meio não perde o resto."""
    pendentes = list((conversa.dados_coletados or {}).get(CHAVE_PENDENTES) or [])
    if not pendentes:
        return False
    while pendentes:
        await conversation.enviar_texto_e_registrar(db, conversa, pendentes[0], sigiloso=True)
        pendentes = pendentes[1:]
        dados = {k: v for k, v in (conversa.dados_coletados or {}).items()
                 if k not in (CHAVE_PENDENTES, CHAVE_CONVITE)}
        if pendentes:
            dados[CHAVE_PENDENTES] = pendentes
        conversa.dados_coletados = dados
        await db.commit()
    return True


async def _tirar_da_fila(db: AsyncSession, conversa: Conversa, agora: datetime) -> None:
    """Fecha a escalada do comprovante. Outro motivo aberto (crise, pedido de
    humano) continua na fila: conferir o Pix não trata dele."""
    from app.services import hoje

    abertas = (await db.execute(select(Escalada).where(
        Escalada.conversa_id == conversa.id, Escalada.resolvida_em.is_(None)))).scalars().all()
    for escalada in abertas:
        if escalada.motivo == "anexo_recebido":
            escalada.resolvida_em = agora
    if all(e.motivo == "anexo_recebido" for e in abertas):
        await hoje._dispensar_sem_resposta(db, conversa)
    await db.commit()
    await db.refresh(conversa)
