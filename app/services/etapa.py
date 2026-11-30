"""Onde cada pessoa parou no caminho até o cadastro.

A lista de conversas dizia "Sofia atendendo" tanto para quem estava conversando
quanto para quem sumiu há 12 horas depois de ouvir o preço. E os Resultados
mostravam quantos viraram cadastro, sem mostrar em que passo os outros ficaram.
Nas 25 conversas reais de 15 a 29/11/2026, 12 das 16 perdas foram logo depois do
preço, e esse número não aparecia em tela nenhuma.

**A etapa é lida das mensagens, não guardada.** Guardar exigiria o modelo avisar
por onde passou, ou uma coluna nova preenchida só daqui para a frente. Lendo as
falas da Sofia, as conversas antigas entram na conta do mesmo jeito. O preço de
ser leitura é depender do texto: se o roteiro deixar de escrever "R$", "nome
completo" ou "tudo certo assim", os marcadores abaixo precisam mudar junto (há
teste que quebra se o roteiro perder essas expressões).
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa, Mensagem

# Em ordem. A etapa de uma conversa é a mais adiantada que ela alcançou.
CHEGOU, PRECO, PEDIMOS, MANDOU, CADASTRADO = "chegou", "preco", "pedimos_dados", "mandou_dados", "cadastrado"
ORDEM = (CHEGOU, PRECO, PEDIMOS, MANDOU, CADASTRADO)

ROTULOS = {
    CHEGOU: "Só chegou",
    PRECO: "Soube o preço",
    PEDIMOS: "Pedimos os dados",
    MANDOU: "Mandou os dados",
    CADASTRADO: "Cadastrada",
}

# Como a etapa aparece no funil dos Resultados ("das N, quantas…").
ROTULOS_FUNIL = {
    PRECO: "souberam o preço",
    PEDIMOS: "receberam o pedido de dados",
    MANDOU: "mandaram os dados",
    CADASTRADO: "foram cadastradas",
}

# Expressões das falas da Sofia (ou da equipe) que marcam cada etapa, em minúsculas.
MARCADORES = {
    PRECO: ("r$",),
    PEDIMOS: ("nome completo",),
    MANDOU: ("tudo certo assim", "deixa eu confirmar", "certo assim?"),
}

# A pessoa "parou" quando a última palavra foi nossa e ela está calada há mais
# que isto. Menos que isso ela pode só estar digitando ou ocupada.
HORAS_PARA_PARAR = 2


def _como_utc(momento: datetime) -> datetime:
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


async def _com_marcador(db: AsyncSession, ids: list[int], expressoes: tuple[str, ...]) -> set[int]:
    q = (
        select(Mensagem.conversa_id)
        .where(
            Mensagem.conversa_id.in_(ids),
            Mensagem.direcao == "enviada",
            or_(*[func.lower(Mensagem.texto).like(f"%{e}%") for e in expressoes]),
        )
        .distinct()
    )
    return {linha[0] for linha in (await db.execute(q)).all()}


async def _ultimas(db: AsyncSession, ids: list[int]) -> dict[int, tuple[str, datetime]]:
    """Direção e hora da última mensagem de cada conversa, numa consulta só."""
    linha = func.row_number().over(
        partition_by=Mensagem.conversa_id,
        order_by=(desc(Mensagem.criada_em), desc(Mensagem.id)),
    ).label("linha")
    sub = (
        select(Mensagem.conversa_id, Mensagem.direcao, Mensagem.criada_em, linha)
        .where(Mensagem.conversa_id.in_(ids))
        .subquery()
    )
    q = select(sub.c.conversa_id, sub.c.direcao, sub.c.criada_em).where(sub.c.linha == 1)
    return {cid: (direcao, quando) for cid, direcao, quando in (await db.execute(q)).all()}


async def das_conversas(
    db: AsyncSession, conversas: list[Conversa], agora: datetime | None = None
) -> dict[int, dict]:
    """`{id: {"chave", "rotulo", "parou"}}` para as conversas dadas.

    Quatro consultas para a página inteira, não uma por linha: a lista é
    recarregada a cada 15 segundos.
    """
    ids = [c.id for c in conversas]
    if not ids:
        return {}
    agora = agora or datetime.now(timezone.utc)
    alcancou = {etapa: await _com_marcador(db, ids, exp) for etapa, exp in MARCADORES.items()}
    ultimas = await _ultimas(db, ids)
    limite = agora - timedelta(hours=HORAS_PARA_PARAR)

    resultado = {}
    for c in conversas:
        dados = c.dados_coletados or {}
        if c.paciente_hamilton_id is not None:
            chave = CADASTRADO
        elif c.id in alcancou[MANDOU] or (dados.get("nome_completo") and dados.get("data_nascimento")):
            chave = MANDOU
        elif c.id in alcancou[PEDIMOS]:
            chave = PEDIMOS
        elif c.id in alcancou[PRECO]:
            chave = PRECO
        else:
            chave = CHEGOU
        direcao, quando = ultimas.get(c.id, (None, None))
        parou = (
            chave != CADASTRADO
            and direcao == "enviada"
            and quando is not None
            and _como_utc(quando) <= limite
        )
        resultado[c.id] = {"chave": chave, "rotulo": ROTULOS[chave], "parou": parou}
    return resultado


async def funil(db: AsyncSession, desde: datetime | None = None, agora: datetime | None = None) -> dict:
    """Das pessoas que chegaram no período, quantas alcançaram cada etapa e onde
    ficaram as que não foram cadastradas. Terapeuta não entra."""
    q = select(Conversa).where(Conversa.eh_terapeuta.is_(False))
    if desde is not None:
        q = q.where(Conversa.criada_em >= desde)
    # Paciente antigo reconhecido pelo telefone não é pessoa nova (mesma regra
    # de `metricas.funil`).
    conversas = [
        c
        for c in (await db.execute(q)).scalars().all()
        if not (c.dados_coletados or {}).get("paciente_reconhecido")
    ]
    etapas = await das_conversas(db, conversas, agora)
    total = len(conversas)
    posicao = {chave: i for i, chave in enumerate(ORDEM)}

    passos = []
    for chave in ORDEM[1:]:
        quantas = sum(1 for e in etapas.values() if posicao[e["chave"]] >= posicao[chave])
        passos.append(
            {
                "chave": chave,
                "rotulo": ROTULOS_FUNIL[chave],
                "quantas": quantas,
                "pct": round(quantas / total * 100) if total else 0,
            }
        )
    pararam = [
        {
            "chave": chave,
            "rotulo": ROTULOS[chave],
            "quantas": sum(1 for e in etapas.values() if e["chave"] == chave and e["parou"]),
        }
        for chave in ORDEM[:-1]
    ]
    return {"total": total, "passos": passos, "pararam": pararam}
