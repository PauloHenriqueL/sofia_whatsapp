"""Anota no painel o que a pessoa já contou, antes de existir cadastro.

Teste em produção de 29/11/2026: a Sofia dizia "anotei que você prefere
psicanálise" e o card "Dados coletados" seguia inteiro em "não informado". Nome,
nascimento, horários e preferência só iam para a ficha quando ela cadastrava ou
passava a conversa. Quem mandava os dados e parava antes de confirmar deixava só
o texto da conversa, e a equipe tinha de reler tudo para saber o que já havia.

**Quando anota.** Quando a conversa esfria: a pessoa está há 10 minutos ou mais
sem escrever e disse algo novo desde a última anotação. Não é a cada resposta
(decisão do Victor): seria uma chamada ao modelo por turno, e no meio da conversa
os dados ainda estão mudando. O disparo é o cron de 30 em 30 minutos, então o
painel fica no máximo uns 40 minutos atrás da conversa.

**Por que relendo a conversa, e não com uma ferramenta de anotar.** Mesmo motivo
do `cadastro_abandonado`: ferramenta depende de o modelo lembrar de chamar.

**O que isto NÃO faz.** Não cadastra, não põe ninguém na fila Hoje e não fala com
a pessoa. A ficha pronta para alguém confirmar continua sendo do
`cadastro_abandonado`, depois de 24h de silêncio. Aqui é só o card da conversa.
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa, Mensagem
from app.services import conversation, llm_client, serializacao

logger = logging.getLogger(__name__)

# Silêncio a partir do qual a conversa é considerada fria.
MINUTOS_DE_SILENCIO = 10

# Conversa parada há mais que isto não é relida: o que havia para anotar já foi
# anotado, ou a conversa é anterior a este módulo e ninguém a está acompanhando.
DIAS_MAXIMOS = 3

# Quem só mandou a primeira mensagem ainda não contou nada.
MINIMO_DE_MENSAGENS = 2

# Cada conversa é uma chamada ao modelo dentro do request do cron, que o
# cron-job.org corta em 30 segundos. O que sobrar fica para a rodada seguinte.
POR_RODADA = 6
# Tempo máximo da rodada. O cron-job.org corta o pedido em 30 segundos e
# desliga a tarefa depois de falhas seguidas; esta rodada divide o pedido com
# lembretes, encaminhamento e mensagens programadas, então para cedo.
SEGUNDOS_POR_RODADA = 10

# Quando foi a última releitura. É por ela que uma conversa só volta a ser lida
# depois de a pessoa escrever de novo.
CHAVE_ANOTADO = "anotado_em"

INSTRUCAO = """Você lê a transcrição de um atendimento por WhatsApp e anota o que a pessoa já informou.

Devolva SÓ um JSON, sem texto em volta, com as chaves que você encontrar:
- nome_completo: o nome de quem vai ser atendido, como a pessoa escreveu
- data_nascimento: no formato AAAA-MM-DD, só se dia, mês e ano foram ditos
- horarios_disponiveis: com as palavras dela
- telefone_contato: só se a pessoa passou um telefone de contato, com DDD
- preferencia_terapeuta: abordagem, gênero ou perfil de terapeuta que ela pediu
- motivo_busca: o que ela disse que a trouxe
- como_conheceu: como ela chegou até a Allos, se ela disse
- observacoes: o que mais importa para quem for atender (valor que ela disse
  conseguir pagar, quando pode começar, quem está escrevendo por quem)

Regras:
- NÃO invente e não deduza. Chave que a pessoa não informou, você omite.
- Só vale o que a PESSOA disse. O que a Sofia ofereceu ou perguntou não é dado.
- Se quem escreve é outra pessoa (mãe cadastrando filho), os dados são do paciente.
- Se ela corrigiu um dado, vale a correção.
- Se não houver nada para anotar, devolva {}."""

CAMPOS_ACEITOS = (
    "nome_completo",
    "data_nascimento",
    "horarios_disponiveis",
    "telefone_contato",
    "preferencia_terapeuta",
    "motivo_busca",
    "como_conheceu",
    "observacoes",
)


def normalizar(bruto: str | None) -> dict:
    """JSON do modelo -> campos aceitos. Diferente do resgate de cadastro, aqui
    ficha pela metade serve: o objetivo é mostrar o que já existe."""
    if not bruto:
        return {}
    texto = bruto.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError:
        logger.warning("Anotação devolveu JSON inválido.")
        return {}
    if not isinstance(dados, dict):
        return {}
    limpo = {
        k: v.strip()[:500]
        for k, v in dados.items()
        if k in CAMPOS_ACEITOS and isinstance(v, str) and v.strip()
    }
    nascimento = limpo.get("data_nascimento")
    if nascimento:
        try:
            datetime.strptime(nascimento, "%Y-%m-%d")
        except ValueError:
            del limpo["data_nascimento"]
    return limpo


def _como_utc(momento: datetime) -> datetime:
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def _ja_lida(conversa: Conversa, ultima_recebida: datetime) -> bool:
    marca = (conversa.dados_coletados or {}).get(CHAVE_ANOTADO)
    if not marca:
        return False
    try:
        return _como_utc(datetime.fromisoformat(marca)) >= _como_utc(ultima_recebida)
    except (TypeError, ValueError):
        return False


async def buscar_frias(db: AsyncSession, agora: datetime) -> list[Conversa]:
    """Conversas sem ficha em que a pessoa disse algo novo e parou de escrever."""
    recebidas = (
        select(
            Mensagem.conversa_id.label("conversa_id"),
            func.max(Mensagem.criada_em).label("ult"),
            func.count(Mensagem.id).label("qtd"),
        )
        .where(Mensagem.direcao == "recebida")
        .group_by(Mensagem.conversa_id)
        .subquery()
    )
    q = (
        select(Conversa, recebidas.c.ult)
        .join(recebidas, recebidas.c.conversa_id == Conversa.id)
        .where(
            Conversa.paciente_hamilton_id.is_(None),
            Conversa.estado.not_in(("cadastrado", "cadastro_pendente")),
            Conversa.arquivada_em.is_(None),
            Conversa.eh_terapeuta.is_(False),
            recebidas.c.qtd >= MINIMO_DE_MENSAGENS,
            recebidas.c.ult <= agora - timedelta(minutes=MINUTOS_DE_SILENCIO),
            recebidas.c.ult >= agora - timedelta(days=DIAS_MAXIMOS),
        )
        .order_by(recebidas.c.ult.desc())
    )
    linhas = (await db.execute(q)).all()
    return [c for c, ult in linhas if not _ja_lida(c, ult)][:POR_RODADA]


async def extrair(db: AsyncSession, conversa: Conversa) -> dict:
    historico = await conversation.carregar_historico(db, conversa)
    transcricao = "\n".join(
        f"{'Pessoa' if m.get('role') == 'user' else 'Sofia'}: {m.get('content')}"
        for m in historico
        if m.get("role") in ("user", "assistant") and m.get("content")
    )
    if not transcricao.strip():
        return {}
    resposta = await llm_client.get_llm_client().gerar_resposta(
        [{"role": "user", "content": transcricao}],
        system_prompt=INSTRUCAO,
    )
    return normalizar(resposta.texto)


async def anotar(db: AsyncSession, conversa: Conversa, agora: datetime) -> int:
    """Relê uma conversa e guarda o que achou. Devolve quantos campos anotou.

    O que já estava na ficha e a releitura não trouxe continua lá: o histórico
    enviado ao modelo é só o trecho recente, e dado antigo não pode sumir por
    ter saído da janela.
    """
    dados = await extrair(db, conversa)
    # Sob o lock da conversa: se a pessoa voltar a escrever neste instante, o
    # turno dela e esta gravação não se atropelam no mesmo JSON.
    async with serializacao.lock_da_conversa(conversa.numero_whatsapp):
        await db.refresh(conversa)
        if conversa.paciente_hamilton_id is not None:
            return 0  # cadastrou enquanto a releitura rodava: a ficha já é a boa
        novos = {**(conversa.dados_coletados or {}), **dados, CHAVE_ANOTADO: agora.isoformat()}
        # UPDATE explícito pelo mesmo motivo de `contato.definir`: `atualizada_em`
        # tem `onupdate`, e a lista de conversas ordena por ela. Anotar não é
        # atividade da pessoa.
        await db.execute(
            update(Conversa)
            .where(Conversa.id == conversa.id)
            .values(dados_coletados=novos, atualizada_em=Conversa.atualizada_em)
        )
        await db.commit()
        await db.refresh(conversa)
    return len(dados)


async def rodar(db: AsyncSession, agora: datetime | None = None) -> dict:
    """Uma rodada, chamada pelo cron de 30 minutos."""
    agora = agora or datetime.now(timezone.utc)
    frias = await buscar_frias(db, agora)
    com_dados = 0
    relidas = 0
    prazo = time.monotonic() + SEGUNDOS_POR_RODADA
    for conversa in frias:
        if time.monotonic() > prazo:
            break  # o resto fica para a próxima rodada
        relidas += 1
        try:
            if await anotar(db, conversa, agora):
                com_dados += 1
        except llm_client.LLMError:
            # Sem marca: a conversa volta na rodada seguinte.
            logger.warning("Anotação: modelo falhou na conversa %s", conversa.id)
        except Exception:  # noqa: BLE001 - uma conversa ruim não para a rodada
            logger.exception("Anotação: falha na conversa %s", conversa.id)
            await db.rollback()
    if frias:
        logger.info("Anotação: %s conversas relidas, %s com dados", relidas, com_dados)
    return {"relidas": relidas, "com_dados": com_dados}
