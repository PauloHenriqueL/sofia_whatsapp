"""Tela "Hoje" — a fila do que precisa de uma pessoa, num lugar só.

Antes desta tela, "o que eu tenho pra fazer agora?" não tinha resposta em lugar
nenhum do painel: escalada aberta e cadastro que falhou moravam na **lista de
conversas** (misturados com todo mundo), alerta de pesquisa e espera pela 1ª
consulta no **acompanhamento**, e falha de cobrança só aparecia como número em
**resultados**. Três telas — e a navegação pra duas delas estava invisível
(as abas nasciam debaixo da topbar fixa).

Duas regras que dão o desenho:

- **A fila não tem recorte de tempo.** Escalada de três semanas atrás continua
  precisando de alguém. Filtrar por "hoje" faria sumir exatamente o caso que a
  tela existe pra pegar — o que foi esquecido. A janela de 7 dias vale só pros
  números e pro resumo do que a Sofia fez sozinha.
- **Uma pendência por conversa.** A mesma pessoa pode disparar dois sinais (o
  comprovante que chega no meio da cobrança abre escalada *e* marca
  `cobranca_status='comprovante'`). Duas linhas pro mesmo atendimento fariam a
  fila mentir o tamanho dela, então vence o sinal mais específico (`PRIORIDADE`).

Só a lista "de olho" toca o Hamilton. Se ele cair, a fila principal e os números
continuam de pé — são todos do banco local.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa, Escalada, Mensagem, MensagemProgramada
from app.services import acompanhamento, cadastro_abandonado, programadas
from app.services import cobranca as cobranca_mod
from app.services import config_negocio, contato, escalation
from app.services import contrato as contrato_mod
from app.services import hamilton_client, metricas, tools

logger = logging.getLogger(__name__)

JANELA_RESUMO_DIAS = 7

# Status de cobrança em que a Sofia parou e não vai sozinha adiante.
COBRANCA_TRAVADA = ("sem_janela", "erro_link")
# Status de cobrança em curso: ela já falou e está esperando a pessoa.
COBRANCA_ANDANDO = ("enviada", "cartao", "pix", "indefinido")

# Quem vence quando a mesma conversa dispara mais de um sinal. Menor = mais forte.
# Escalada ganha porque é o único caso em que a Sofia **parou de responder**:
# a pessoa está falando com um bot que não vai mais falar de volta.
PRIORIDADE = {
    "escalada": 0,
    "cadastro_falhou": 1,
    "alerta_pesquisa": 2,
    "cobranca_travada": 3,
    # Depois das travas, antes do "de olho": tem ficha esperando um clique, e
    # ninguém está bloqueado — mas a pessoa acha que já se cadastrou.
    "cadastro_a_confirmar": 4,
    "sem_resposta": 5,
    # A Sofia chamou no dia combinado e a pessoa não respondeu: alguém precisa
    # decidir se liga, escreve de novo ou encerra.
    "retomada_sem_resposta": 6,
    # "de olho" usa o mesmo dedupe; espera longa vence cobrança sem resposta
    "primeira_consulta": 10,
    "cobranca_sem_resposta": 11,
    # Contrato por último de propósito: quem não pagou é mais urgente que quem
    # não assinou, e costuma ser a mesma pessoa. Acima, a fila mostraria
    # "contrato pendente" pra alguém cujo problema real é o pagamento.
    "contrato_pendente": 12,
    # O combinado de chamar de volta: só para a equipe ver que existe.
    "retomada_marcada": 13,
}

ROTULOS = {
    "escalada": "Escalada",
    "cadastro_falhou": "Cadastro falhou",
    "alerta_pesquisa": "Alerta",
    "cobranca_travada": "Cobrança travada",
    "cadastro_a_confirmar": "Cadastro a confirmar",
    "sem_resposta": "Esperando resposta",
    "primeira_consulta": "1ª consulta",
    "cobranca_sem_resposta": "Sem resposta",
    "contrato_pendente": "Contrato",
    "retomada_sem_resposta": "Chamada de volta",
    "retomada_marcada": "Combinado",
}


def _nome(conversa: Conversa) -> str:
    # `nome_terapeuta`: a conversa de terapeuta também escala (services/ferias.py).
    dados = conversa.dados_coletados or {}
    return dados.get("nome_completo") or dados.get("nome_terapeuta") or conversa.numero_whatsapp


def _corte(agora: datetime) -> datetime:
    return agora - timedelta(days=JANELA_RESUMO_DIAS)


async def _escaladas_abertas(db: AsyncSession) -> list[dict[str, Any]]:
    q = (
        select(Escalada, Conversa)
        .join(Conversa, Escalada.conversa_id == Conversa.id)
        .where(Escalada.resolvida_em.is_(None), Conversa.arquivada_em.is_(None))
        .order_by(Escalada.criada_em.desc())
    )
    return [
        {
            "tipo": "escalada",
            "conversa_id": c.id,
            "nome": _nome(c),
            "numero": c.numero_whatsapp,
            "texto": tools.MOTIVO_LABELS.get(e.motivo, e.motivo),
            "motivo": e.motivo,
            "quando": e.criada_em,
        }
        for e, c in (await db.execute(q)).all()
    ]


async def _cadastros_falhos(db: AsyncSession) -> list[dict[str, Any]]:
    q = select(Conversa).where(
        Conversa.estado == "cadastro_pendente", Conversa.arquivada_em.is_(None)
    )
    return [
        {
            "tipo": "cadastro_falhou",
            "conversa_id": c.id,
            "nome": _nome(c),
            "numero": c.numero_whatsapp,
            "texto": "a Sofia coletou tudo mas o Hamilton recusou — precisa cadastrar à mão",
            "quando": c.atualizada_em,
        }
        for c in (await db.execute(q)).scalars().all()
    ]


async def _cadastros_a_confirmar(db: AsyncSession) -> list[dict[str, Any]]:
    """Quem passou os dados e sumiu antes de confirmar (`cadastro_abandonado`).

    A Sofia releu a conversa e deixou a ficha montada; falta alguém olhar o
    histórico e clicar em "Cadastrar no Hamilton". **Não é cadastro pendente de
    erro** — o Hamilton nem foi chamado ainda, de propósito: dá pra saber que a
    pessoa passou os dados, não que ela quis ser cadastrada.
    """
    return [
        {
            "tipo": "cadastro_a_confirmar",
            "conversa_id": c.id,
            "nome": _nome(c),
            "numero": c.numero_whatsapp,
            "texto": "passou os dados e sumiu antes de confirmar — revise e cadastre",
            "quando": c.atualizada_em,
        }
        for c in await cadastro_abandonado.aguardando_confirmacao(db)
    ]


async def _cobrancas_travadas(db: AsyncSession) -> list[dict[str, Any]]:
    q = select(Conversa).where(
        Conversa.cobranca_status.in_(COBRANCA_TRAVADA),
        Conversa.cobranca_resolvida_em.is_(None),
        Conversa.arquivada_em.is_(None),
    )
    return [
        {
            "tipo": "cobranca_travada",
            "conversa_id": c.id,
            "nome": _nome(c),
            "numero": c.numero_whatsapp,
            "texto": cobranca_mod.STATUS_LABELS.get(c.cobranca_status or "", "cobrança travada"),
            "quando": c.cobranca_iniciada_em or c.atualizada_em,
        }
        for c in (await db.execute(q)).scalars().all()
    ]


async def _sem_resposta(db: AsyncSession) -> list[dict[str, Any]]:
    """Conversa com a equipe (modo humano) em que a pessoa falou por último.

    26/11: a Thainá assumiu uma conversa sem escalada aberta, o paciente mandou
    nome e horários às 18h12, e a Hoje dizia "0 esperando você". Assumir não
    abre escalada, então nada dela entrava aqui.

    "Falou por último" ignora as falas do bot: o aviso automático ("a Thainá já
    foi avisada") não é resposta de ninguém.
    """
    ultima = (
        select(func.max(Mensagem.id))
        .where(
            Mensagem.conversa_id == Conversa.id,
            Mensagem.origem.in_(("paciente", "thaina")),
        )
        .correlate(Conversa)
        .scalar_subquery()
    )
    q = (
        select(Conversa, Mensagem)
        .join(Mensagem, Mensagem.id == ultima)
        .where(
            Conversa.modo == "humano",
            Conversa.arquivada_em.is_(None),
            Mensagem.origem == "paciente",
        )
    )
    return [
        {
            "tipo": "sem_resposta",
            "conversa_id": c.id,
            "nome": _nome(c),
            "numero": c.numero_whatsapp,
            "texto": "escreveu e ninguém da equipe respondeu ainda",
            "quando": m.criada_em,
        }
        for c, m in (await db.execute(q)).all()
        # Marcado como resolvido até esta mensagem: só volta se ela escrever de novo.
        if m.id > (_dispensadas(c).get("sem_resposta") or 0)
    ]


async def _alertas(db: AsyncSession) -> list[dict[str, Any]]:
    return [
        {
            "tipo": "alerta_pesquisa",
            "conversa_id": a["conversa_id"],
            "nome": a["nome"],
            "numero": a["numero"],
            "texto": a["motivos"] or "a pesquisa terminou com sinal ruim",
            "quando": a["quando"],
        }
        for a in await acompanhamento.listar_alertas_pesquisa(db)
    ]


async def _sem_terapeutas(db: AsyncSession, itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tira da fila as conversas marcadas como de terapeuta (services/contato.py).

    Num lugar só, depois de juntar tudo: a fila nasce de seis consultas
    diferentes, e filtrar em cada uma é o tipo de regra que a sétima esquece.
    A escalada aberta continua existindo e aparece na tela da conversa.
    """
    if not itens:
        return itens
    terapeutas = await contato.ids_de_terapeutas(db)
    # Exceção (Demanda G): o terapeuta que respondeu a um contato que a equipe
    # iniciou é alguém esperando resposta de uma pessoa, como qualquer escalada.
    return [
        i
        for i in itens
        if i["conversa_id"] not in terapeutas or i.get("motivo") == "respondeu_contato"
    ]


def _dedupe(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Uma linha por conversa: fica o sinal mais forte (ver PRIORIDADE)."""
    melhor: dict[int, dict[str, Any]] = {}
    for item in itens:
        atual = melhor.get(item["conversa_id"])
        if atual is None or PRIORIDADE.get(item["tipo"], 99) < PRIORIDADE.get(atual["tipo"], 99):
            melhor[item["conversa_id"]] = item
    return list(melhor.values())


def _ordenar(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mais recente primeiro. `quando` nulo vai pro fim em vez de estourar."""
    antigo = datetime.min.replace(tzinfo=timezone.utc)

    def chave(i):
        q = i.get("quando")
        if not isinstance(q, datetime):
            return antigo
        return q if q.tzinfo else q.replace(tzinfo=timezone.utc)

    return sorted(itens, key=chave, reverse=True)


# Chamada de volta: quanto esperar pela resposta antes de avisar a equipe, e até
# quando o aviso fica na fila.
RETOMADA_ESPERA = timedelta(hours=24)
RETOMADA_VALIDADE = timedelta(days=7)


def _utc(valor: datetime) -> datetime:
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


async def _respondeu_depois(db: AsyncSession, conversa_id: int, desde: datetime) -> bool:
    ultima = (
        await db.execute(
            select(func.max(Mensagem.criada_em)).where(
                Mensagem.conversa_id == conversa_id, Mensagem.origem == "paciente"
            )
        )
    ).scalar_one_or_none()
    return ultima is not None and _utc(ultima) > _utc(desde)


async def _retomadas_sem_resposta(
    db: AsyncSession, agora: datetime | None = None
) -> list[dict[str, Any]]:
    """A Sofia chamou no dia combinado e a pessoa não respondeu em 24h, ou a
    mensagem nem conseguiu sair.

    O combinado ("me chama em fevereiro") é a promessa mais fácil de a casa
    esquecer: a pessoa não vai cobrar. Quando a retomada automática não dá em
    nada, ela vira uma linha aqui para alguém decidir o que fazer.
    """
    agora = agora or datetime.now(timezone.utc)
    linhas = (
        await db.execute(
            select(MensagemProgramada, Conversa)
            .join(Conversa, Conversa.id == MensagemProgramada.conversa_id)
            .where(
                MensagemProgramada.cancelada_em.is_(None),
                MensagemProgramada.enviar_em >= agora - RETOMADA_VALIDADE,
                MensagemProgramada.enviar_em <= agora,
                Conversa.arquivada_em.is_(None),
                Conversa.paciente_hamilton_id.is_(None),
            )
        )
    ).all()
    itens = []
    for p, c in linhas:
        if p.id in (_dispensadas(c).get("retomadas") or []):
            continue  # alguém já marcou como resolvido na tela Hoje
        if p.enviada_em is None:
            if (p.tentativas or 0) < programadas.TENTATIVAS_MAXIMAS:
                continue  # ainda vai tentar sozinha
            texto = "combinou de ser chamada hoje e a mensagem não saiu: chame à mão"
            quando = p.enviar_em
        else:
            if _utc(p.enviada_em) > agora - RETOMADA_ESPERA:
                continue  # ainda está no prazo de responder
            if await _respondeu_depois(db, c.id, p.enviada_em):
                continue
            texto = "a Sofia chamou no dia combinado e a pessoa não respondeu"
            quando = p.enviada_em
        itens.append(
            {
                "tipo": "retomada_sem_resposta",
                "conversa_id": c.id,
                "nome": _nome(c),
                "numero": c.numero_whatsapp,
                "texto": texto,
                "quando": quando,
            }
        )
    return itens


async def _retomadas_marcadas(db: AsyncSession, agora: datetime) -> list[dict[str, Any]]:
    """Os combinados de chamar de volta que ainda vão acontecer."""
    linhas = (
        await db.execute(
            select(MensagemProgramada, Conversa)
            .join(Conversa, Conversa.id == MensagemProgramada.conversa_id)
            .where(
                MensagemProgramada.cancelada_em.is_(None),
                MensagemProgramada.enviada_em.is_(None),
                MensagemProgramada.enviar_em > agora,
                Conversa.arquivada_em.is_(None),
            )
            .order_by(MensagemProgramada.enviar_em)
        )
    ).all()
    itens = []
    for p, c in linhas:
        dia = programadas.em_brasilia(p.enviar_em)
        quem = "a Sofia" if p.criada_por == programadas.SOFIA else p.criada_por
        itens.append(
            {
                "tipo": "retomada_marcada",
                "rotulo": ROTULOS["retomada_marcada"],
                "conversa_id": c.id,
                "nome": _nome(c),
                "numero": c.numero_whatsapp,
                "texto": f"{quem} combinou de chamar em {dia:%d/%m}, às {dia:%Hh%M}",
                "quando": None,
            }
        )
    return itens


async def listar_pendencias(db: AsyncSession) -> list[dict[str, Any]]:
    """A fila "precisa de você agora". Só banco local — nunca depende do Hamilton."""
    itens = (
        await _escaladas_abertas(db)
        + await _cadastros_falhos(db)
        + await _alertas(db)
        + await _cobrancas_travadas(db)
        + await _cadastros_a_confirmar(db)
        + await _sem_resposta(db)
        + await _retomadas_sem_resposta(db)
    )
    itens = await _sem_terapeutas(db, itens)
    for i in itens:
        i["rotulo"] = ROTULOS[i["tipo"]]
        if i["tipo"] in CONFIRMACOES:
            i["confirmacao"] = CONFIRMACOES[i["tipo"]].format(nome=i["nome"])
    return _ordenar(_dedupe(itens))


async def listar_pendencias_seguro(db: AsyncSession) -> list[dict[str, Any]]:
    """Como `listar_pendencias`, mas nunca derruba a página que só quer o contador."""
    try:
        return await listar_pendencias(db)
    except Exception:  # pragma: no cover - contador nunca pode derrubar uma página
        logger.exception("Falha ao listar pendências")
        return []


async def contar_pendencias(db: AsyncSession) -> int:
    """Só o número, pro contador na aba. Roda em toda página do painel."""
    return len(await listar_pendencias_seguro(db))


# --- Marcar como resolvido ----------------------------------------------------
# A tela dizia "fica aqui até alguém resolver", mas o único jeito de tirar um
# item era agir na conversa. Muita coisa se resolve fora dela (a Thainá ligou,
# o paciente mandou só um "obrigado", a cobrança foi acertada por fora).
#
# Cada tipo grava no campo que já existia para ele, para o item sair e **não
# voltar sozinho**. O que nasce de fato novo (a pessoa escreve de novo, outra
# chamada de volta vence) volta a aparecer, porque é outra pendência.
#
# `cadastro_falhou` fica sem o botão de propósito: "resolver" sem cadastrar
# deixaria a conversa sem `paciente_hamilton_id`, e é por ele que a cobrança
# automática, a pesquisa e o encaminhamento acham a pessoa. Os caminhos que
# tiram esse item da fila já existem: "Cadastrar no Hamilton" na conversa
# (procura antes de criar, então liga a ficha feita à mão) ou arquivar.

# Marcadores no `dados_coletados`, como `cadastro_abandonado.CHAVE_TENTATIVA`:
# coluna nova pediria migração para um dado que só esta tela lê.
CHAVE_DISPENSADAS = "pendencias_resolvidas"
CHAVE_FICHA_DESCARTADA = "cadastro_auto_descartado_em"

# O texto do `confirm()` de cada tipo. Diz o que acontece e o que NÃO acontece.
CONFIRMACOES = {
    "escalada": (
        "Marcar a escalada de {nome} como resolvida?\n\n"
        "A conversa continua com a equipe: a Sofia só volta a responder se alguém "
        "clicar em \"Devolver ao bot\" na conversa. Se a pessoa escrever de novo, "
        "ela volta para esta fila."
    ),
    "alerta_pesquisa": (
        "Marcar o alerta de pesquisa de {nome} como resolvido?\n\n"
        "A avaliação continua guardada na conversa, e dá para reabrir o alerta por lá."
    ),
    "cobranca_travada": (
        "Marcar a cobrança de {nome} como resolvida?\n\n"
        "Ela vai para \"Resolvidos\" no Acompanhamento, onde dá para reabrir."
    ),
    "cadastro_a_confirmar": (
        "Descartar a ficha que a Sofia montou para {nome}?\n\n"
        "Nada vai para o Hamilton. O que a pessoa contou continua na conversa."
    ),
    "sem_resposta": (
        "Marcar {nome} como resolvido sem responder?\n\n"
        "Use quando não há o que responder (um \"obrigado\", por exemplo). "
        "Se a pessoa escrever de novo, ela volta para esta fila."
    ),
    "retomada_sem_resposta": (
        "Marcar a chamada de volta de {nome} como resolvida?\n\n"
        "Nada é enviado à pessoa. Um novo combinado de chamar de volta aparece de novo."
    ),
}
RESOLVIVEIS = frozenset(CONFIRMACOES)


class NaoResolvivel(ValueError):
    """Tipo de pendência que não tem "marcar como resolvido"."""


def _dispensadas(conversa: Conversa) -> dict[str, Any]:
    valor = (conversa.dados_coletados or {}).get(CHAVE_DISPENSADAS)
    return valor if isinstance(valor, dict) else {}


async def _gravar_dados(db: AsyncSession, conversa: Conversa, dados: dict) -> None:
    """`UPDATE` explícito: marcar resolvido não é atividade da conversa.

    Pelo ORM, o `onupdate` de `atualizada_em` jogaria a conversa para o topo da
    lista de conversas (que ordena por ela) e mudaria o "quando" de outros itens
    desta fila. Mesmo cuidado de `anotacao.py`.
    """
    await db.execute(
        update(Conversa)
        .where(Conversa.id == conversa.id)
        .values(dados_coletados=dados, atualizada_em=Conversa.atualizada_em)
    )


async def _dispensar(db: AsyncSession, conversa: Conversa, chave: str, valor: Any) -> None:
    dados = dict(conversa.dados_coletados or {})
    dados[CHAVE_DISPENSADAS] = {**_dispensadas(conversa), chave: valor}
    await _gravar_dados(db, conversa, dados)


async def _ultima_do_paciente(db: AsyncSession, conversa_id: int) -> int | None:
    return (
        await db.execute(
            select(func.max(Mensagem.id)).where(
                Mensagem.conversa_id == conversa_id, Mensagem.origem == "paciente"
            )
        )
    ).scalar_one_or_none()


async def _dispensar_sem_resposta(db: AsyncSession, conversa: Conversa) -> None:
    """Guarda até qual mensagem da pessoa já foi tratada. Ela escrevendo de novo,
    a mensagem nova tem id maior e a conversa volta para a fila."""
    ultima = await _ultima_do_paciente(db, conversa.id)
    if ultima is not None:
        await _dispensar(db, conversa, "sem_resposta", ultima)


async def _dispensar_retomadas(db: AsyncSession, conversa: Conversa, agora: datetime) -> None:
    """Guarda os ids das chamadas de volta já vencidas desta conversa.

    Por id, e não por "até tal id": um combinado programado antes pode vencer
    depois, e esse ainda não foi visto por ninguém. Não marca `cancelada_em`:
    na tela da conversa a mensagem que saiu apareceria como "Cancelada", e a
    que falhou deixaria de segurar o follow-up (`seguimento.py`).
    """
    ids = (
        await db.execute(
            select(MensagemProgramada.id).where(
                MensagemProgramada.conversa_id == conversa.id,
                MensagemProgramada.cancelada_em.is_(None),
                MensagemProgramada.enviar_em >= agora - RETOMADA_VALIDADE,
                MensagemProgramada.enviar_em <= agora,
            )
        )
    ).scalars().all()
    if ids:
        ja = set(_dispensadas(conversa).get("retomadas") or [])
        await _dispensar(db, conversa, "retomadas", sorted(ja | set(ids)))


async def _descartar_ficha(db: AsyncSession, conversa: Conversa, agora: datetime) -> None:
    """Tira a marca de "ficha pronta". A de tentativa fica: é ela que impede o
    cron (`cadastro_abandonado.buscar_abandonadas`) de montar a ficha de novo."""
    dados = {
        k: v
        for k, v in (conversa.dados_coletados or {}).items()
        if k != cadastro_abandonado.CHAVE_PRONTO
    }
    dados[CHAVE_FICHA_DESCARTADA] = agora.isoformat()
    await _gravar_dados(db, conversa, dados)


async def marcar_resolvida(
    db: AsyncSession, conversa: Conversa, tipo: str, agora: datetime | None = None
) -> None:
    """O botão "Marcar como resolvido" da fila. Comita.

    Levanta `NaoResolvivel` para tipo sem botão (ver o comentário da seção).
    """
    if tipo not in RESOLVIVEIS:
        raise NaoResolvivel(tipo)
    agora = agora or datetime.now(timezone.utc)

    if tipo == "escalada":
        # Todas as abertas: a fila mostra uma linha por conversa, e fechar só uma
        # deixaria a próxima no lugar. Não muda o `modo` (quem atende é outra
        # decisão, com botão próprio na conversa). Sem dispensar o "sem
        # resposta", a mesma pessoa voltaria na hora com outro rótulo, porque a
        # conversa segue com a equipe e foi ela quem falou por último.
        await escalation.resolver_abertas(db, conversa)
        await _dispensar_sem_resposta(db, conversa)
    elif tipo == "alerta_pesquisa":
        await acompanhamento.marcar_alerta_resolvido(db, conversa)
    elif tipo == "cobranca_travada":
        await acompanhamento.marcar_cobranca_resolvida(db, conversa)
    elif tipo == "cadastro_a_confirmar":
        await _descartar_ficha(db, conversa, agora)
    elif tipo == "sem_resposta":
        await _dispensar_sem_resposta(db, conversa)
    elif tipo == "retomada_sem_resposta":
        await _dispensar_retomadas(db, conversa, agora)
    await db.commit()
    logger.info("Pendência %s da conversa %s marcada como resolvida", tipo, conversa.id)


async def _de_olho(db: AsyncSession, agora: datetime, hamilton) -> tuple[list, str | None]:
    """O que ainda não travou mas tem relógio correndo."""
    itens: list[dict[str, Any]] = []

    # Cobrança em curso: a Sofia falou e a pessoa não respondeu. Não é pendência
    # (ela ainda vai mandar o lembrete sozinha), mas some da vista sem isto.
    # O convite (janela fechada) também: até 07/12/2026 ele não aparecia aqui.
    q = select(Conversa).where(
        or_(
            and_(
                Conversa.cobranca_iniciada_em.isnot(None),
                Conversa.cobranca_encerrada_em.is_(None),
                Conversa.cobranca_status.in_(COBRANCA_ANDANDO),
            ),
            and_(
                Conversa.cobranca_iniciada_em.is_(None),
                Conversa.cobranca_status == cobranca_mod.CONVITE,
                Conversa.cobranca_resolvida_em.is_(None),
            ),
        ),
        Conversa.arquivada_em.is_(None),
    )
    for c in (await db.execute(q)).scalars().all():
        itens.append(
            {
                "tipo": "cobranca_sem_resposta",
                "rotulo": ROTULOS["cobranca_sem_resposta"],
                "conversa_id": c.id,
                "nome": _nome(c),
                "numero": c.numero_whatsapp,
                "texto": cobranca_mod.STATUS_LABELS.get(
                    c.cobranca_status or "", "cobrança em curso"
                ),
                "quando": c.cobranca_iniciada_em or cobranca_mod.convite_enviado_em(c),
            }
        )

    # Espera pela 1ª consulta fora da meta. Único trecho que fala com o Hamilton.
    erro = None
    try:
        dados = await acompanhamento.montar_acompanhamento(db, hamilton=hamilton, agora=agora)
        erro = dados.get("erro")
        for e in dados["espera"]:
            if not e.get("fora_da_meta"):
                continue
            texto = f"cadastrada há {e['dias']} dias e ainda não foi atendida"
            if e.get("talvez_nao_marcada"):
                texto += " — pode ser que a sessão aconteceu e ninguém marcou no Hamilton"
            itens.append(
                {
                    "tipo": "primeira_consulta",
                    "rotulo": ROTULOS["primeira_consulta"],
                    "conversa_id": e["conversa_id"],
                    "nome": e["nome"],
                    "numero": e["numero"],
                    "texto": texto,
                    "dias": e["dias"],
                    "quando": None,
                }
            )
    except hamilton_client.HamiltonError as exc:  # pragma: no cover - rede
        logger.error("Hamilton fora ao montar 'de olho': %s", exc)
        erro = "Não consegui falar com o Hamilton agora — a espera pela 1ª consulta não está aqui."

    itens.extend(await _contratos_pendentes(db, agora, hamilton))
    itens.extend(await _retomadas_marcadas(db, agora))
    itens = await _sem_terapeutas(db, itens)

    # Espera longa primeiro; o resto por recência.
    itens.sort(key=lambda i: i.get("dias") or 0, reverse=True)
    return _dedupe(itens), erro


async def _contratos_pendentes(db: AsyncSession, agora: datetime, hamilton) -> list[dict[str, Any]]:
    """Quem recebeu o contrato e ainda não assinou (Demanda E).

    Sem recorte de tempo, como o resto da tela: contrato esquecido há um mês é
    exatamente o que não pode sumir da vista.

    O estado mora no Hamilton, então isto é uma chamada em lote — e, como todo o
    "de olho", **degrada em silêncio**: Hamilton fora, a linha some e o resto da
    fila continua de pé. Contrato pendente não é urgência; virar erro na tela
    seria pior que não aparecer.
    """
    if not contrato_mod.ativo():
        return []
    cliente = hamilton or hamilton_client.get_hamilton_client()
    try:
        pendentes = await cliente.contratos_pendentes()
    except hamilton_client.HamiltonError as exc:
        logger.warning("Não consegui listar contratos pendentes: %s", exc)
        return []
    if not pendentes:
        return []

    por_paciente = {p["paciente_id"]: p for p in pendentes if p.get("paciente_id")}
    q = select(Conversa).where(
        Conversa.paciente_hamilton_id.in_(list(por_paciente)),
        Conversa.arquivada_em.is_(None),
    )
    itens: list[dict[str, Any]] = []
    for c in (await db.execute(q)).scalars().all():
        dado = por_paciente.get(c.paciente_hamilton_id)
        if not dado:
            continue
        enviado = _quando(dado.get("enviado_em"))
        dias = (agora - enviado).days if enviado else 0
        itens.append(
            {
                "tipo": "contrato_pendente",
                "rotulo": ROTULOS["contrato_pendente"],
                "conversa_id": c.id,
                "nome": _nome(c),
                "numero": c.numero_whatsapp,
                "texto": (
                    f"contrato enviado há {dias} dias e ainda não assinado"
                    if dias
                    else "contrato enviado e ainda não assinado"
                ),
                "quando": enviado,
            }
        )
    return itens


def _quando(iso: str | None) -> datetime | None:
    """ISO do Hamilton -> datetime aware. Data ilegível vira None, não exceção."""
    if not iso:
        return None
    try:
        valor = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


async def _contar(db: AsyncSession, coluna, desde: datetime) -> int:
    q = (
        select(func.count())
        .select_from(Conversa)
        .where(coluna >= desde, Conversa.eh_terapeuta.is_(False))
    )
    return int((await db.execute(q)).scalar() or 0)


async def _resumo(db: AsyncSession, agora: datetime) -> list[dict[str, Any]]:
    """O que a Sofia resolveu sozinha na janela. Não tem ação — é só notícia.

    A janela é de 7 dias, e não do dia: num dia só quase nada acontece e o bloco
    viveria vazio, dando a impressão errada de que ela não fez nada.
    """
    desde = _corte(agora)
    linhas: list[dict[str, Any]] = []

    cadastros = await _contar(db, Conversa.cadastrado_em, desde)
    if cadastros:
        hoje = await _contar(
            db, Conversa.cadastrado_em, agora.replace(hour=0, minute=0, second=0, microsecond=0)
        )
        linhas.append(
            {
                "titulo": f"{cadastros} {'cadastro novo' if cadastros == 1 else 'cadastros novos'} no Hamilton",
                "detalhe": f"{hoje} hoje" if hoje else "nenhum hoje",
            }
        )

    pesquisas = await _contar(db, Conversa.pesquisa_iniciada_em, desde)
    if pesquisas:
        alertas = await _contar(db, Conversa.alerta_pesquisa_em, desde)
        linhas.append(
            {
                # "Em andamento", não "conduzidas": `pesquisa_iniciada_em` é
                # zerado quando a pesquisa termina, então este número só enxerga
                # as que ainda estão abertas. Dizer "conduzidas" mostrava 0 logo
                # depois de duas pesquisas respondidas.
                "titulo": f"{pesquisas} {'pesquisa em andamento' if pesquisas == 1 else 'pesquisas em andamento'}",
                "detalhe": (
                    f"{alertas} {'virou alerta' if alertas == 1 else 'viraram alerta'}"
                    if alertas
                    else "nenhuma acendeu alerta"
                ),
            }
        )

    # Conta as cobranças que a Sofia ABRIU (`cobranca_iniciada_em` nunca é limpo).
    # Antes contava `cobranca_encerrada_em` e dizia "conduzida até o fim, sem
    # ninguém precisar entrar" — mas a cobrança só se encerra por falta de
    # resposta, janela fechada, escalada ou a Thainá assumindo. Nenhum desses é
    # um pagamento: a frase era falsa em todos os casos possíveis.
    cobrancas = await _contar(db, Conversa.cobranca_iniciada_em, desde)
    if cobrancas:
        linhas.append(
            {
                "titulo": f"{cobrancas} {'cobrança iniciada' if cobrancas == 1 else 'cobranças iniciadas'} pela Sofia",
                "detalhe": "se foi paga, você vê em Pagamentos",
            }
        )
    return linhas


async def montar_hoje(
    db: AsyncSession,
    hamilton=None,
    agora: datetime | None = None,
    pendencias: list[dict[str, Any]] | None = None,
) -> dict:
    """`pendencias` pode vir pré-calculada (ex.: já buscada pela dependência da
    topbar) pra não repetir as mesmas 5 queries duas vezes na mesma request."""
    agora = agora or datetime.now(timezone.utc)
    hamilton = hamilton or hamilton_client.get_hamilton_client()
    desde = _corte(agora)

    if pendencias is None:
        pendencias = await listar_pendencias(db)
    de_olho, erro = await _de_olho(db, agora, hamilton)

    # Lead e cadastro do MESMO grupo (quem chegou na janela). Ver `metricas.funil`.
    funil = await metricas.funil(db, desde)
    return {
        "pendencias": pendencias,
        "de_olho": de_olho,
        "resumo": await _resumo(db, agora),
        "erro": erro,
        "janela_dias": JANELA_RESUMO_DIAS,
        "numeros": {
            "pendentes": len(pendencias),
            "funil": funil,
            "frase_funil": metricas.frase_do_funil(funil, f"dos últimos {JANELA_RESUMO_DIAS} dias"),
        },
        "automacoes": [
            {
                "ligada": bool(config_negocio.valor("cobranca_ativa")),
                "on": "cobrando mensalidade",
                "off": "sem cobrar mensalidade",
            },
            {
                "ligada": bool(config_negocio.valor("pesquisa_entrada_ativa")),
                "on": "pedindo o ORS de entrada",
                "off": "sem pedir o ORS de entrada",
            },
            {
                "ligada": bool(config_negocio.valor("transcrever_audio")),
                "on": "ouvindo áudios",
                "off": "sem ouvir áudios",
            },
        ],
    }
