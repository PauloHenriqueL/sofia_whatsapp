"""Paciente que não pagou a 1ª mensalidade: aviso ao terapeuta (03/12/2026).

Pedido da Thainá. Não havia protocolo: o paciente seguia em sessão sem pagar e
ninguém avisava o terapeuta. O caminho:

1. **A Sofia identifica.** Passados `DIAS_DEPOIS` dias do fim da cobrança dela
   (sem resposta, ficou de pensar, escolheu Pix e não mandou comprovante…), sem
   pagamento no Stripe e sem "Resolvido" no painel, a pessoa aparece na tela
   Hoje, no card "Sem pagamento depois da 1ª sessão".
2. **A coordenação confirma com um toque** ("Avisar terapeuta"). Não é
   automático de propósito: o Pix só vira "pago" quando alguém confere o
   comprovante, e um aviso errado levaria o terapeuta a encerrar o tratamento
   de quem pagou.
3. **A Sofia avisa o terapeuta** pelo template `template_pagamento_pendente`,
   sem o nome do paciente (o template aparece na tela bloqueada do celular,
   mesma regra dos lembretes de agenda). O toque em "Ver" traz o nome completo
   e a orientação, já dentro da conversa.

**Quem é o terapeuta** a Sofia guarda no "Aceito" do encaminhamento
(`CHAVE_TERAPEUTA` na conversa do paciente), porque o Hamilton não o informa à
Sofia. Quem foi encaminhado antes disso (ou à mão, no Hamilton) aparece no card
como "terapeuta não registrado": o aviso vai à mão.
"""

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.services import config_negocio, conversation, pagamentos, whatsapp_client
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)

DIAS_DEPOIS = 3
CHAVE_TERAPEUTA = "terapeuta_vinculado"  # {"id", "nome", "telefone"} no "Aceito"
CHAVE_AVISADO = "aviso_sem_pagamento_em"
PREFIXO_BOTAO = "pagpend:"

# Fim de cobrança que não é pagamento nem está com alguém conferindo.
# "comprovante" fica de fora: a coordenação ainda vai conferir o Pix.
# "convite_sem_resposta" (07/12/2026): não respondeu ao convite nem ao lembrete.
STATUS_SEM_PAGAMENTO = (
    "sem_resposta", "indefinido", "pix", "cartao", "enviada", "erro_link", "sem_janela",
    "convite_sem_resposta",
)
# A Sofia não chegou a falar de valor com a pessoa: o card avisa, para a
# coordenação decidir com isso à vista antes de avisar o terapeuta.
STATUS_NAO_COBRADO = ("convite_sem_resposta",)

TEXTO_DETALHE = (
    "O pagamento da primeira mensalidade de {paciente} não foi feito. Na próxima sessão, "
    "ou pelo WhatsApp, converse com o paciente sobre a descontinuidade do tratamento. "
    "Deixe claro que a Allos está de portas abertas para recebê-lo num momento melhor "
    "para ele: a ideia é encerrar com acolhimento, sem que ele se sinta constrangido.\n\n"
    "Assim que comunicar ao paciente, registre a desistência no Hamilton, descrevendo o "
    "motivo. Se ele disser que já pagou, peça o comprovante e avise a coordenação."
)
TEXTO_NAO_ACHEI = "Não encontrei esse aviso. Fale com a coordenação, por favor."


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _aware(valor: datetime | None) -> datetime | None:
    if valor is not None and valor.tzinfo is None:
        return valor.replace(tzinfo=timezone.utc)
    return valor


def _digitos(numero: str | None) -> str:
    return re.sub(r"\D", "", numero or "")


def terapeuta_de(conversa: Conversa) -> dict:
    dado = (conversa.dados_coletados or {}).get(CHAVE_TERAPEUTA)
    return dado if isinstance(dado, dict) else {}


def guardar_terapeuta(conversa: Conversa, terapeuta: dict | None) -> None:
    """Chamado no "Aceito" do encaminhamento: o vínculo nasce ali."""
    if not terapeuta or not terapeuta.get("telefone"):
        return
    conversa.dados_coletados = {
        **(conversa.dados_coletados or {}),
        CHAVE_TERAPEUTA: {
            "id": terapeuta.get("id"),
            "nome": terapeuta.get("nome"),
            "telefone": terapeuta.get("telefone"),
        },
    }


def template_configurado() -> str:
    return str(config_negocio.valor("template_pagamento_pendente") or "").strip()


async def pendentes(db: AsyncSession, agora: datetime | None = None) -> list[dict]:
    """Quem a cobrança não fechou há `DIAS_DEPOIS` dias e ainda não foi avisado."""
    agora = agora or _agora()
    limite = agora - timedelta(days=DIAS_DEPOIS)
    conversas = (
        await db.execute(
            select(Conversa).where(
                Conversa.paciente_hamilton_id.isnot(None),
                Conversa.eh_terapeuta.is_(False),
                Conversa.cobranca_encerrada_em.isnot(None),
                Conversa.cobranca_resolvida_em.is_(None),
                Conversa.cobranca_status.in_(STATUS_SEM_PAGAMENTO),
            )
        )
    ).scalars().all()
    itens = []
    for c in conversas:
        dados = c.dados_coletados or {}
        if dados.get(CHAVE_AVISADO) or dados.get("is_parceria"):
            continue
        if (_aware(c.cobranca_encerrada_em) or agora) > limite:
            continue
        terapeuta = terapeuta_de(c)
        itens.append({
            "conversa_id": c.id,
            "nome": dados.get("nome_completo") or c.numero_whatsapp,
            "terapeuta": terapeuta.get("nome"),
            "stripe_ref": c.stripe_ref,
            "quando": c.cobranca_encerrada_em,
            "nao_cobrado": c.cobranca_status in STATUS_NAO_COBRADO,
        })
    await _completar_terapeutas(db, conversas, itens)
    # Pagou no cartão depois do fim da cobrança: some do card.
    try:
        await pagamentos.anotar_pagamentos(itens)
    except Exception:  # noqa: BLE001 — sem a anotação o card só fica mais cauteloso
        logger.warning("Não deu para conferir pagamentos no Stripe para o card de sem pagamento")
    return [
        i for i in itens
        if (i.get("pagamento") or {}).get("estado") not in ("pago", "ativa")
    ]


async def _completar_terapeutas(db: AsyncSession, conversas, itens: list[dict]) -> None:
    """Quem não tem o terapeuta guardado (encaminhado antes de 03/12, ou à mão)
    pergunta ao Hamilton, que passou a informar o terapeuta de hoje. Hamilton
    antigo ou fora do ar: fica como está ("avise à mão")."""
    from app.services import hamilton_client

    por_id = {c.id: c for c in conversas}
    faltam = [por_id[i["conversa_id"]] for i in itens if not i.get("terapeuta")]
    if not faltam:
        return
    try:
        status = await hamilton_client.get_hamilton_client().status_primeira_consulta(
            [c.paciente_hamilton_id for c in faltam])
    except Exception:  # noqa: BLE001
        logger.warning("Hamilton fora: terapeuta dos pacientes sem pagamento não conferido")
        return
    mudou = False
    for c in faltam:
        terapeuta = (status.get(c.paciente_hamilton_id) or {}).get("terapeuta")
        if isinstance(terapeuta, dict) and terapeuta.get("telefone"):
            guardar_terapeuta(c, terapeuta)
            mudou = True
    if mudou:
        await db.commit()
    for i in itens:
        i["terapeuta"] = i.get("terapeuta") or terapeuta_de(por_id[i["conversa_id"]]).get("nome")


async def avisar_terapeuta(db: AsyncSession, conversa: Conversa) -> str:
    """Manda o template ao terapeuta. Devolve o código do resultado para a tela."""
    if not terapeuta_de(conversa).get("telefone"):
        await _completar_terapeutas(db, [conversa], [{"conversa_id": conversa.id}])
    terapeuta = terapeuta_de(conversa)
    if not terapeuta.get("telefone"):
        return "sem_terapeuta"
    template = template_configurado()
    if not template:
        return "sem_template"
    primeiro = (str(terapeuta.get("nome") or "").split() or [""])[0]
    try:
        await whatsapp_client.enviar_template(
            terapeuta["telefone"], template, [primeiro or "tudo bem"],
            botoes=[f"{PREFIXO_BOTAO}{conversa.id}"],
        )
    except whatsapp_client.WhatsAppError as exc:
        logger.error("Aviso de pagamento pendente (conversa %s) não saiu: %s", conversa.id, exc)
        return "erro"
    conversa.dados_coletados = {
        **(conversa.dados_coletados or {}), CHAVE_AVISADO: _agora().isoformat()}
    await db.commit()
    logger.info("Terapeuta avisado de pagamento pendente (conversa %s)", conversa.id)
    return "avisado"


def codigo_do_botao(codigo: str | None) -> int | None:
    if not codigo or not str(codigo).startswith(PREFIXO_BOTAO):
        return None
    resto = str(codigo)[len(PREFIXO_BOTAO):]
    return int(resto) if resto.isdigit() else None


async def responder_botao(db: AsyncSession, conversa_terapeuta: Conversa, conversa_id: int) -> None:
    """O terapeuta tocou em "Ver": nome completo e orientação, se o aviso é dele.

    Confere que quem tocou é o terapeuta guardado no vínculo: o código do
    botão não pode virar jeito de outra pessoa ler o nome de um paciente."""
    paciente = await db.get(Conversa, conversa_id)
    dono = _digitos(terapeuta_de(paciente).get("telefone")) if paciente else ""
    quem = _digitos(conversa_terapeuta.numero_whatsapp)
    if not paciente or not dono or dono[-8:] != quem[-8:]:
        logger.warning("Botão de pagamento pendente sem dono conferido (%s)",
                       mascarar_telefone(conversa_terapeuta.numero_whatsapp))
        await conversation.enviar_texto_e_registrar(db, conversa_terapeuta, TEXTO_NAO_ACHEI)
        return
    nome = (paciente.dados_coletados or {}).get("nome_completo") or "seu paciente"
    await conversation.enviar_texto_e_registrar(
        db, conversa_terapeuta, TEXTO_DETALHE.format(paciente=nome), sigiloso=True)
