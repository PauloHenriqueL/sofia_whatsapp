"""Leitura e conciliação do Stripe (painel da Thainá).

Link e assinatura novos no Stripe fecharam (A21): a mensalidade nova sai do
Hamilton/Asaas e a neuro é gerada pela coordenadora no Hamilton. Ficam:
- **Reconciliador (`limitar_parcelado`):** põe o fim da linha nas assinaturas de
  parcelado que ainda não têm. Ver o bloco de decisão acima da função.
- **Listagem das assinaturas** e **status por referência:** dado um
  `sub_`/`cs_`/`cus_`/`plink_`/URL do link, resolve na API do Stripe em que pé
  está o pagamento daquele paciente.
"""

import asyncio
import calendar
import logging
import re
from datetime import datetime, timedelta, timezone

from app.services import stripe_client
from app.services.stripe_client import StripeError  # re-export pros routers

__all__ = ["StripeError", "ErroValidacao"]

logger = logging.getLogger(__name__)

# Teto por rodada do reconciliador. Ele cancela assinatura de paciente real; um
# bug meu com a conta inteira na mão vira cancelamento em massa. Passando disso,
# a rodada para e reporta — a próxima pega o resto.
LIMITE_POR_RODADA = 20

# Folga entre a última cobrança devida e o cancelamento. A fatura N sai um MÊS
# antes do corte, então um dia de folga não corre risco de matar a Nª — e sobra
# margem pra fuso e pro horário em que o Stripe roda o faturamento.
FOLGA_CANCELAMENTO = timedelta(days=1)


# Status do Stripe -> rótulo em português (o usuário não deve ver `past_due`).
STATUS_ASSINATURA = {
    "active": "Ativa",
    "past_due": "Atrasada",
    "canceled": "Cancelada",
    "trialing": "Teste",
    "unpaid": "Não paga",
    "incomplete": "Incompleta",
    "incomplete_expired": "Expirada",
}
STATUS_FATURA = {
    "paid": "Paga",
    "open": "Em aberto",
    "draft": "Rascunho",
    "void": "Anulada",
    "uncollectible": "Incobrável",
}

# Estado unificado do vínculo paciente <-> Stripe (badge no painel).
ROTULO_ESTADO = {
    "pago": "Pago",
    "ativa": "Assinatura ativa",
    "atrasada": "Pagamento atrasado",
    "aguardando": "Aguardando pagamento",
    "cancelada": "Cancelada",
    "sem_assinatura": "Sem assinatura",
    "nao_encontrado": "Não encontrado no Stripe",
    "erro": "Stripe indisponível",
}


class ErroValidacao(ValueError):
    """Entrada inválida do formulário; a mensagem é mostrada à Thainá."""


def fmt_centavos(centavos: int) -> str:
    """Centavos (como o Stripe trabalha) -> 'R$ 1.234,56'."""
    reais = f"{centavos / 100:.2f}".replace(".", ",")
    inteiro, _, decimais = reais.partition(",")
    inteiro = re.sub(r"\B(?=(\d{3})+(?!\d))", ".", inteiro)
    return f"R$ {inteiro},{decimais}"


# ── Reconciliador: o parcelado que precisa acabar ─────────────────────────────
#
# 🔴 O bug que isto conserta: `cancel_at` NÃO é parâmetro de criação. Nem em
# Checkout Session nem em Payment Link — a API responde
# `400 parameter_unknown: Received unknown parameter: subscription_data[cancel_at]`.
# A versão anterior mandava esse campo e "provava" o limite com um teste que
# mockava a chamada ao Stripe: suite verde, feature morta, e no painel do site
# (que nunca mandou nada) 18 assinaturas de parcelado cobrando pra sempre — uma
# delas cobrou 5 parcelas num plano de 4.
#
# Como `cancel_at` só existe em `POST /subscriptions/{id}`, o limite só pode ser
# posto DEPOIS que a pessoa paga. Sem webhook (decisão do projeto), isso vira
# reconciliação por cron. A latência não importa: a cobrança indevida só viria um
# mês depois do checkout, e a rodada é diária — 30 dias de margem.
#
# ⚠️ **O discriminador é `metadata.parcelas_total`, e só ele.** Na conta real ele
# separa com precisão total: 18/18 parcelados de neuro têm, 0/30 mensalidades de
# terapia têm. Confundir os dois aqui cancela a terapia contínua de um paciente
# que está pagando em dia — o erro oposto, e pior. Assinatura que parece neuro e
# não tem o campo NÃO é tocada: vira alerta pra alguém olhar.


def _somar_meses(quando: datetime, meses: int) -> datetime:
    """Soma meses de calendário, ancorando no dia original (como o Stripe faz).

    Sempre a partir da âncora ORIGINAL, nunca iterando mês a mês: 31/01 + 1 mês é
    28/02, mas 31/01 + 2 meses é 31/03, e não 28/03.
    """
    total = quando.month - 1 + meses
    ano, mes = quando.year + total // 12, total % 12 + 1
    return quando.replace(
        year=ano, month=mes, day=min(quando.day, calendar.monthrange(ano, mes)[1])
    )


def _ancora(sub: dict) -> datetime | None:
    marca = sub.get("billing_cycle_anchor") or sub.get("start_date") or sub.get("created")
    return datetime.fromtimestamp(marca, timezone.utc) if marca else None


def plano_de_limite(sub: dict, pagas: int) -> dict | None:
    """O que fazer com esta assinatura. `None` = não mexer.

    Devolve `{acao, quando, motivo}`. `acao` é `cancel_at` (data futura, ainda
    faltam parcelas) ou `nao_renovar` (já pagou tudo: corta na virada do período,
    sem gerar fatura nova).
    """
    metadata = sub.get("metadata") or {}
    total = int(metadata.get("parcelas_total") or 0)
    if total <= 0:
        return None
    if sub.get("cancel_at") or sub.get("cancel_at_period_end"):
        return None  # já tem fim; não sobrescreve o que alguém definiu à mão

    if pagas >= total:
        motivo = f"{pagas} de {total} parcelas pagas"
        if pagas > total:
            motivo += f" — JÁ COBROU {pagas - total} A MAIS"
        return {"acao": "nao_renovar", "quando": None, "motivo": motivo}

    ancora = _ancora(sub)
    if ancora is None:
        return None
    # Fatura 1 sai na âncora, fatura N em âncora+(N-1) meses, fatura N+1 em
    # âncora+N meses. Cortar um dia antes dessa última mata só a indevida.
    corte = _somar_meses(ancora, total) - FOLGA_CANCELAMENTO
    return {
        "acao": "cancel_at",
        "quando": int(corte.timestamp()),
        "motivo": f"{pagas} de {total} parcelas pagas; encerra em {corte:%d/%m/%Y}",
    }


def _parece_neuro(nome_produto: str) -> bool:
    return "neuro" in (nome_produto or "").lower()


async def limitar_parcelado(*, simular: bool = True, limite: int = LIMITE_POR_RODADA) -> dict:
    """Põe o fim da linha nas assinaturas de parcelado que não têm.

    `simular=True` (padrão) não escreve nada: devolve exatamente o que faria. É o
    modo usado pro relatório de conferência antes de mexer em paciente real.
    """
    # `paginas=20`: a varredura tem que ser da conta INTEIRA. Uma assinatura fora
    # da primeira página é um paciente que segue sendo cobrado depois da última
    # parcela — exatamente o que isto conserta.
    ativas = [
        s
        for s in await stripe_client.listar_assinaturas(status="all", limite=100, paginas=20)
        if s.get("status") in ("active", "past_due", "trialing")
    ]
    candidatas = [s for s in ativas if (s.get("metadata") or {}).get("parcelas_total")]

    async def _pagas(sub: dict) -> int:
        try:
            faturas = await stripe_client.listar_faturas(sub["id"], limite=100)
        except StripeError:
            return -1  # não sei contar -> não mexo
        return sum(1 for f in faturas if f.get("status") == "paid")

    contagens = await asyncio.gather(*(_pagas(s) for s in candidatas))

    planejadas: list[dict] = []
    ja_ok = 0
    for sub, pagas in zip(candidatas, contagens):
        if pagas < 0:
            continue
        plano = plano_de_limite(sub, pagas)
        if plano is None:
            ja_ok += 1
            continue
        metadata = sub.get("metadata") or {}
        planejadas.append(
            {
                "id": sub["id"],
                "nome": metadata.get("nome_cliente") or "(sem nome)",
                "parcelas_pagas": pagas,
                "parcelas_total": int(metadata["parcelas_total"]),
                "excedente": max(0, pagas - int(metadata["parcelas_total"])),
                **plano,
            }
        )

    truncado = len(planejadas) > limite
    if truncado:
        # Teto de segurança: nunca some com o resto em silêncio.
        logger.warning(
            "limitar_parcelado: %d assinaturas a ajustar, teto de %d — %d ficaram pra próxima",
            len(planejadas),
            limite,
            len(planejadas) - limite,
        )
        planejadas = planejadas[:limite]

    if not simular:
        for item in planejadas:
            corpo = (
                {"cancel_at": item["quando"]}
                if item["acao"] == "cancel_at"
                else {"cancel_at_period_end": True}
            )
            try:
                await stripe_client.atualizar_assinatura(item["id"], corpo)
                item["aplicado"] = True
                logger.info(
                    "limitar_parcelado: %s -> %s (%s)", item["id"], item["acao"], item["motivo"]
                )
            except StripeError:
                item["aplicado"] = False
                logger.error("limitar_parcelado: falhei em %s", item["id"])

    return {
        "simulado": simular,
        "planejadas": planejadas,
        "ja_limitadas": ja_ok,
        "truncado": truncado,
        "alertas": await _neuro_sem_plano(ativas),
    }


async def _neuro_sem_plano(ativas: list[dict]) -> list[dict]:
    """Assinatura que parece neuro e não diz em quantas parcelas — nunca tocada.

    Existe porque degradar em silêncio já custou uma demanda inteira neste
    projeto. Se o formato do metadata mudar, isto aparece no painel em vez de o
    reconciliador simplesmente parar de enxergar o parcelado.
    """
    suspeitas = [s for s in ativas if not (s.get("metadata") or {}).get("parcelas_total")]
    if not suspeitas:
        return []
    try:
        produtos = await stripe_client.listar_produtos()
    except StripeError:
        return []
    alertas = []
    for sub in suspeitas:
        item = ((sub.get("items") or {}).get("data") or [{}])[0]
        preco = item.get("price") or {}
        if not preco.get("recurring"):
            continue
        nome_produto = produtos.get(preco.get("product"), "")
        if _parece_neuro(nome_produto):
            alertas.append({"id": sub["id"], "produto": nome_produto, "status": sub.get("status")})
    return alertas


# ── Listagem de assinaturas (aba Assinaturas) ─────────────────────────────────


def tipo_da_assinatura(sub: dict) -> str:
    """neuro (parcelado) ou clinica (mensalidade contínua).

    `metadata.tipo` só existe nas criadas pela Sofia — 3 das 51 da conta. Sem o
    fallback por `parcelas_total`, as 18 de neuro do painel antigo apareciam
    rotuladas como "Terapia" e o filtro "Neuro (parcelado)" vinha vazio.
    """
    metadata = sub.get("metadata") or {}
    if metadata.get("tipo") in ("neuro", "clinica"):
        return metadata["tipo"]
    return "neuro" if metadata.get("parcelas_total") else "clinica"


def nome_do_cliente(sub: dict) -> str:
    """Nome do paciente, com a cadeia de fallback do legado.

    `nome_cliente` cobre as 18 do painel antigo de neuro; `customer.name` (que
    exige expandir o cliente) cobre outras 29, incluindo as que vieram do
    Hamilton. Sobram 4 sem nome nenhum em toda a conta.
    """
    metadata = sub.get("metadata") or {}
    cliente = sub.get("customer") if isinstance(sub.get("customer"), dict) else {}
    return (
        metadata.get("nome_cliente")
        or metadata.get("patient_name")
        or (cliente or {}).get("name")
        or "(sem nome)"
    )


async def listar_assinaturas_painel(status: str = "all", tipo: str = "all") -> list[dict]:
    """Assinaturas ao vivo do Stripe, com faturas, no formato do painel.

    N+1 assumido (uma chamada de faturas por assinatura, em paralelo) — ok até
    ~100 assinaturas; acima disso, paginar e carregar faturas sob demanda.
    """
    assinaturas = await stripe_client.listar_assinaturas(
        status=None if status == "all" else status, expand=["data.customer"]
    )

    async def _montar(sub: dict) -> dict | None:
        sub_tipo = tipo_da_assinatura(sub)
        if tipo != "all" and sub_tipo != tipo:
            return None
        try:
            faturas = await stripe_client.listar_faturas(sub["id"])
        except StripeError:
            faturas = []
        agora_ms = datetime.now(timezone.utc).timestamp() * 1000
        pagas = [f for f in faturas if f.get("status") == "paid"]
        atrasadas = [
            f
            for f in faturas
            if f.get("status") == "open" and f.get("due_date") and f["due_date"] * 1000 < agora_ms
        ]
        item = (sub.get("items") or {}).get("data") or [{}]
        metadata = sub.get("metadata") or {}
        total = int(metadata.get("parcelas_total") or 0)
        return {
            "id": sub["id"],
            "nome_cliente": nome_do_cliente(sub),
            "paciente_id": metadata.get("paciente_id") or "",
            "status": sub.get("status"),
            "status_rotulo": STATUS_ASSINATURA.get(sub.get("status"), sub.get("status")),
            "tipo": sub_tipo,
            "valor_parcela": fmt_centavos((item[0].get("price") or {}).get("unit_amount") or 0),
            "parcelas_pagas": len(pagas),
            "parcelas_total": total,
            "parcelas_atrasadas": len(atrasadas),
            # Parcelado sem fim marcado é o bug do `cancel_at`: fica visível na
            # tela em vez de só no log do cron.
            "sem_limite": bool(total)
            and not (sub.get("cancel_at") or sub.get("cancel_at_period_end")),
            "nao_renova": bool(sub.get("cancel_at_period_end")),
            "criado_em": sub.get("created"),
            "cancela_em": sub.get("cancel_at"),
            "faturas": [
                {
                    "numero": f.get("number"),
                    "valor": fmt_centavos(f.get("amount_due") or 0),
                    "status": f.get("status"),
                    "status_rotulo": STATUS_FATURA.get(f.get("status"), f.get("status")),
                    "criada_em": f.get("created"),
                    "url_pagamento": f.get("hosted_invoice_url"),
                    "url_pdf": f.get("invoice_pdf"),
                }
                for f in faturas
            ],
        }

    montadas = await asyncio.gather(*(_montar(s) for s in assinaturas))
    return [m for m in montadas if m]


# ── Vínculo paciente <-> Stripe (a referência) ────────────────────────────────


def interpretar_referencia(texto: str) -> tuple[str, str]:
    """Normaliza o que a Thainá colou -> (tipo, id/url).

    Aceita: `sub_...` (assinatura), `cs_...` (checkout), `cus_...` (cliente),
    `plink_...` ou a URL do link de pagamento (buy.stripe.com). URLs de checkout
    (checkout.stripe.com) contêm o `cs_...` e também são aceitas.
    """
    ref = (texto or "").strip()
    if re.fullmatch(r"sub_[A-Za-z0-9]+", ref):
        return ("assinatura", ref)
    if re.fullmatch(r"cs_[A-Za-z0-9_]+", ref):
        return ("checkout", ref)
    if re.fullmatch(r"cus_[A-Za-z0-9]+", ref):
        return ("cliente", ref)
    if re.fullmatch(r"plink_[A-Za-z0-9]+", ref):
        return ("link", ref)
    if ref.startswith("https://buy.stripe.com/"):
        return ("link_url", ref)
    achado = re.search(r"cs_[A-Za-z0-9_]+", ref)
    if ref.startswith("https://checkout.stripe.com/") and achado:
        return ("checkout", achado.group())
    raise ErroValidacao(
        "Não reconheci essa referência. Aceito o ID da assinatura (sub_...), do "
        "checkout (cs_...), do cliente (cus_...) ou a URL do link de pagamento "
        "(buy.stripe.com/...)."
    )


def _estado(chave: str, detalhe: str = "") -> dict:
    return {"estado": chave, "rotulo": ROTULO_ESTADO[chave], "detalhe": detalhe}


async def _status_da_assinatura(assinatura_id: str) -> dict:
    sub = await stripe_client.obter_assinatura(assinatura_id)
    status = sub.get("status")
    metadata = sub.get("metadata") or {}
    total = int(metadata.get("parcelas_total") or 0)

    if status in ("active", "trialing"):
        try:
            faturas = await stripe_client.listar_faturas(assinatura_id)
            pagas = sum(1 for f in faturas if f.get("status") == "paid")
        except StripeError:
            pagas = 0
        detalhe = (
            f"{pagas} de {total} parcelas pagas" if total else f"{pagas} mensalidade(s) paga(s)"
        )
        return _estado("ativa", detalhe)
    if status in ("past_due", "unpaid"):
        return _estado("atrasada")
    if status == "canceled":
        # Parcelamento que se cancelou após pagar tudo = quitado, não "cancelada".
        if total:
            try:
                faturas = await stripe_client.listar_faturas(assinatura_id)
                pagas = sum(1 for f in faturas if f.get("status") == "paid")
            except StripeError:
                pagas = 0
            if pagas >= total:
                return _estado("pago", f"{pagas}x pagas")
        return _estado("cancelada")
    return _estado("aguardando")  # incomplete / incomplete_expired


async def status_da_referencia(ref: str) -> dict:
    """Estado unificado do pagamento: {estado, rotulo, detalhe}.

    Nunca levanta exceção: referência inválida ou Stripe fora do ar viram
    estados ("nao_encontrado" / "erro") — o painel sempre renderiza.
    """
    try:
        tipo, valor = interpretar_referencia(ref)
    except ErroValidacao:
        return _estado("nao_encontrado")

    try:
        if tipo == "assinatura":
            return await _status_da_assinatura(valor)

        if tipo == "checkout":
            session = await stripe_client.obter_checkout_session(valor)
            if session.get("subscription"):
                return await _status_da_assinatura(session["subscription"])
            if session.get("payment_status") == "paid":
                return _estado("pago")
            if session.get("status") == "expired":
                return _estado("cancelada", "link de pagamento expirou")
            return _estado("aguardando", "link enviado, ainda sem pagamento")

        if tipo == "cliente":
            subs = await stripe_client.listar_assinaturas(customer=valor, limite=10)
            if not subs:
                return _estado("sem_assinatura")
            return await _status_da_assinatura(subs[0]["id"])  # a mais recente

        # tipo em ("link", "link_url"): payment link — pode ser pagamento único
        # (neuro 1x) OU assinatura (parcelado e mensalidade, desde a troca de
        # Checkout Session por Payment Link). Sem o desvio pra assinatura abaixo,
        # todo parcelado apareceria como "Pago" já na primeira parcela.
        plink_id = valor
        if tipo == "link_url":
            links = await stripe_client.listar_payment_links()
            plink_id = next((pl["id"] for pl in links if pl.get("url") == valor), None)
            if plink_id is None:
                return _estado("nao_encontrado")
        sessions = await stripe_client.listar_sessions_do_payment_link(plink_id)
        assinatura = next((s["subscription"] for s in sessions if s.get("subscription")), None)
        if assinatura:
            return await _status_da_assinatura(assinatura)
        if any(s.get("payment_status") == "paid" for s in sessions):
            return _estado("pago")
        return _estado("aguardando", "link enviado, ainda sem pagamento")
    except StripeError:
        return _estado("erro")


async def anotar_pagamentos(itens: list[dict]) -> None:
    """Anexa `item["pagamento"]` (status) aos itens de cobrança que têm ref.

    Usado pela fila "Pronto pra cobrança" do acompanhamento. Tolerante: sem
    chave configurada ou com Stripe fora do ar, os itens ficam sem a anotação.
    """
    if not stripe_client.configurado():
        return
    com_ref = [i for i in itens if i.get("stripe_ref")]
    if not com_ref:
        return
    statuses = await asyncio.gather(*(status_da_referencia(i["stripe_ref"]) for i in com_ref))
    for item, st in zip(com_ref, statuses):
        item["pagamento"] = st
