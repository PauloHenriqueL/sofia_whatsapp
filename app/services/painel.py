"""Operações do painel da Thainá (consultas e ações sobre conversas).

Compartilhado pelos routers de API (JSON) e de painel (HTML/HTMX) para não
duplicar a lógica de listar, responder, assumir e devolver ao bot.
"""

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import String, asc, cast, delete, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.config import settings
from app.models import Conversa, Escalada, Mensagem, MensagemProgramada, Midia
from app.services import conversation, escalation, whatsapp_client

logger = logging.getLogger(__name__)


def url_hamilton_paciente(paciente_hamilton_id: int | None) -> str | None:
    """URL da tela de edição do paciente no Hamilton.

    É onde a Thainá completa os campos que a Sofia não coleta na conversa.
    Devolve None enquanto o paciente ainda não tem cadastro no Hamilton.
    """
    if not paciente_hamilton_id:
        return None
    base = settings.hamilton_api_url.rstrip("/")
    return f"{base}/api/v1/pacientes/{paciente_hamilton_id}/editar/"


# Colunas pelas quais a Thainá pode ordenar a lista, e como cada uma ordena.
# `preview` não entra: é derivado de subquery por linha, ordenar por ele não
# ajuda ninguém a se localizar.
ORDENS = {
    "numero_whatsapp": "Número",
    "nome": "Nome",
    "modo": "Modo",
    "estado": "Estado",
    "atualizada_em": "Atividade",
}

# Filtros do menu (chave -> rótulo). Ficam aqui, e não no template, porque o
# router precisa deles pra montar o contexto e os testes pra iterar.
FILTROS = {
    "todas": "Todas as conversas",
    "humano": "Em modo humano",
    "escalada": "Em escalada",
    "cadastradas_hoje": "Cadastradas hoje",
    "cadastrados": "Já no Hamilton",
    "arquivadas": "Arquivadas",
}

# Rótulo amigável de cada estado da conversa (o valor cru vai pro banco).
# Só os quatro que o código realmente grava. `qualificando` e `coletando_dados`
# eram letra morta: nenhum caminho de produção os escrevia (nem havia CSS pros
# badges), então prometiam uma granularidade que a lista nunca teve.
ESTADOS = {
    "novo": "Novo",
    "cadastrado": "Cadastrado",
    "cadastro_pendente": "Cadastro pendente",
    "escalado": "Escalado",
}


def rotulo_estado(estado: str) -> str:
    """Rótulo legível do estado; estado desconhecido volta cru (nunca esconde)."""
    return ESTADOS.get(estado, estado)


def rotulo_motivo(motivo: str) -> str:
    """Rótulo legível do motivo da escalada (reusa o mapa do alerta da Thainá)."""
    from app.services import tools

    return tools.MOTIVO_LABELS.get(motivo, motivo)


def _aplicar_filtro(q, filtro: str):
    if filtro == "arquivadas":
        return q.where(Conversa.arquivada_em.isnot(None))
    # Arquivada não aparece em nenhum outro filtro (nem no padrão "todas") —
    # a exclusão vem ANTES dos branches pra nenhum filtro vazar arquivadas.
    # O /api/conversas usa o mesmo listar_conversas e herda isso (intencional).
    q = q.where(Conversa.arquivada_em.is_(None))
    if filtro == "humano":
        return q.where(Conversa.modo == "humano")
    if filtro == "escalada":
        return q.where(Conversa.estado == "escalado")
    if filtro == "cadastradas_hoje":
        inicio = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        # `cadastrado_em`, não `atualizada_em`: esta última tem `onupdate`, então
        # qualquer mensagem nova de um paciente antigo o fazia reaparecer como
        # "cadastrado hoje". Conversas anteriores à coluna têm `cadastrado_em`
        # NULL e ficam de fora — o que é correto: não dá pra saber a data delas.
        return q.where(Conversa.cadastrado_em >= inicio)
    if filtro == "cadastrados":
        # Pacientes que já entraram no Hamilton (têm pk lá).
        return q.where(Conversa.paciente_hamilton_id.isnot(None))
    return q


# As duas listas do painel (Demanda G): pacientes em /painel/conversas e
# terapeutas em /painel/terapeutas. `None` = as duas juntas (só a API JSON).
# "conversas" mostra todo mundo: paciente e terapeuta, com etiqueta (decisão do
# Paulo, 23/11 — os avisos a terapeuta têm de aparecer junto). "terapeutas" é o
# recorte só deles. Até 23/11 a aba Conversas era só de paciente (Demanda G).
LISTAS = ("conversas", "terapeutas")


def _aplicar_lista(q, lista: str | None):
    if lista == "terapeutas":
        return q.where(Conversa.eh_terapeuta.is_(True))
    return q


def _aplicar_busca(q, busca: str):
    """Busca por número, nome do paciente ou texto de qualquer mensagem.

    Número e texto de mensagem são colunas, resolvem no SQL. O nome mora em
    `dados_coletados` (JSON) e não dá pra filtrar de forma portável entre SQLite
    e Postgres, então casamos por `LIKE` no JSON serializado — grosseiro, mas
    suficiente pra uma busca de painel e portável. Falso positivo aqui só faz
    aparecer uma linha a mais, nunca esconde.
    """
    termo = f"%{busca}%"
    msgs = select(Mensagem.conversa_id).where(Mensagem.texto.ilike(termo))
    return q.where(
        or_(
            Conversa.numero_whatsapp.ilike(termo),
            cast(Conversa.dados_coletados, String).ilike(termo),
            Conversa.id.in_(msgs),
        )
    )


def _coluna_de_ordem(ordem: str) -> Any:
    """Coluna SQL da chave de ordenação. Chave desconhecida cai no padrão.

    Nunca interpola `ordem` em SQL (viria da querystring): só resolve contra a
    allowlist `ORDENS`. `nome` mora no JSON `dados_coletados`; ordenar pelo JSON
    serializado agrupa bem, porque o nome é a primeira chave.
    """
    if ordem == "nome":
        return cast(Conversa.dados_coletados, String)
    if ordem in ORDENS:
        return getattr(Conversa, ordem, Conversa.atualizada_em)
    return Conversa.atualizada_em


def _aplicar_ordem(q, ordem: str, descendente: bool):
    coluna = _coluna_de_ordem(ordem)
    return q.order_by(desc(coluna) if descendente else asc(coluna))


async def listar_conversas(
    db: AsyncSession,
    filtro: str = "todas",
    limite: int = 50,
    offset: int = 0,
    busca: str = "",
    ordem: str = "atualizada_em",
    descendente: bool = True,
    lista: str | None = None,
) -> list[dict]:
    """Lista conversas com preview da última mensagem, filtradas/ordenadas/buscadas.

    `busca` casa número, nome do paciente ou o texto de qualquer mensagem da
    conversa. `ordem` é uma chave de `ORDENS` (o resto cai no padrão). Filtro,
    busca, ordenação e paginação ficam no SQL (a lista cresce com o tempo).
    """
    busca = (busca or "").strip()
    q = _aplicar_lista(_aplicar_filtro(select(Conversa), filtro), lista)
    if busca:
        q = _aplicar_busca(q, busca)
    q = _aplicar_ordem(q, ordem, descendente).limit(limite).offset(offset)
    conversas = (await db.execute(q)).scalars().all()
    previews = await _previews_ultima_mensagem(db, [c.id for c in conversas])
    # Import aqui: `etapa` não depende do painel, mas mantém o topo do módulo
    # como estava.
    from app.services import etapa

    etapas = await etapa.das_conversas(db, [c for c in conversas if not c.eh_terapeuta])

    resultado = []
    for c in conversas:
        resultado.append(
            {
                "id": c.id,
                "numero_whatsapp": c.numero_whatsapp,
                # Paciente tem `nome_completo` (ele se apresenta); terapeuta não
                # conversa com a Sofia, então o nome vem do cadastro do Hamilton.
                "nome": (c.dados_coletados or {}).get("nome_completo")
                or (c.dados_coletados or {}).get("nome_terapeuta"),
                "modo": c.modo,
                "estado": c.estado,
                "paciente_hamilton_id": c.paciente_hamilton_id,
                "hamilton_url": url_hamilton_paciente(c.paciente_hamilton_id),
                "atualizada_em": c.atualizada_em,
                "arquivada_em": c.arquivada_em,
                "eh_terapeuta": c.eh_terapeuta,
                "preview": previews.get(c.id),
                # Onde a pessoa está no caminho até o cadastro (ver etapa.py).
                "etapa": etapas.get(c.id),
            }
        )
    return resultado


async def _previews_ultima_mensagem(db: AsyncSession, conversa_ids: list[int]) -> dict[int, str]:
    """Última mensagem de cada conversa, numa query só (não uma por linha).

    A lista é paginada mas ainda assim tem até `POR_PAGINA` conversas, e este
    endpoint é a home HTMX-polled a cada 15s — uma query por conversa vira até
    51 idas ao banco por poll. `row_number()` particionado por conversa resolve
    em uma única consulta; funciona igual em SQLite e Postgres.
    """
    if not conversa_ids:
        return {}
    linha = func.row_number().over(
        partition_by=Mensagem.conversa_id,
        order_by=(desc(Mensagem.criada_em), desc(Mensagem.id)),
    ).label("linha")
    sub = (
        select(Mensagem.conversa_id, Mensagem.texto, linha)
        .where(Mensagem.conversa_id.in_(conversa_ids))
        .subquery()
    )
    q = select(sub.c.conversa_id, sub.c.texto).where(sub.c.linha == 1)
    rows = (await db.execute(q)).all()
    return {cid: texto[:80] for cid, texto in rows if texto}


async def obter_conversa(db: AsyncSession, conversa_id: int) -> Conversa | None:
    return await db.get(Conversa, conversa_id)


async def opcoes_de_pacientes(db: AsyncSession, limite: int = 100) -> list[dict]:
    """Conversas recentes como opções de vínculo (dropdown da tela de pagamentos)."""
    q = select(Conversa).order_by(desc(Conversa.atualizada_em)).limit(limite)
    conversas = (await db.execute(q)).scalars().all()
    return [
        {
            "id": c.id,
            "rotulo": (c.dados_coletados or {}).get("nome_completo") or c.numero_whatsapp,
            "numero": c.numero_whatsapp,
        }
        for c in conversas
    ]


async def obter_midia(db: AsyncSession, midia_id: int) -> Midia | None:
    """Anexo com os bytes carregados (a coluna `conteudo` é deferred por padrão)."""
    return await db.get(Midia, midia_id, options=[undefer(Midia.conteudo)])


async def carregar_mensagens(db: AsyncSession, conversa_id: int) -> list[Mensagem]:
    """Mensagens da conversa em ordem cronológica (para exibir no chat)."""
    result = await db.execute(
        select(Mensagem)
        .where(Mensagem.conversa_id == conversa_id)
        .order_by(Mensagem.criada_em, Mensagem.id)
    )
    return list(result.scalars().all())


async def listar_escaladas(db: AsyncSession, conversa_id: int) -> list[Escalada]:
    """Escaladas da conversa, mais recentes primeiro.

    Nunca eram mostradas em lugar nenhum do painel, apesar de `motivo` e `contexto`
    existirem desde o Passo 3. A Thainá abria a conversa e tinha que ler todas as
    mensagens pra descobrir por que aquilo tinha caído no colo dela.
    """
    result = await db.execute(
        select(Escalada)
        .where(Escalada.conversa_id == conversa_id)
        .order_by(Escalada.criada_em.desc(), Escalada.id.desc())
    )
    return list(result.scalars().all())


async def _citada(
    db: AsyncSession, conversa: Conversa, responde_a_id: int | None
) -> Mensagem | None:
    """Mensagem citada, se ela existir e for **desta** conversa.

    A checagem de conversa importa: `responde_a_id` vem do formulário, e sem ela a
    Thainá (ou alguém com a sessão dela) citaria mensagem de outro paciente.
    """
    if not responde_a_id:
        return None
    msg = await db.get(Mensagem, responde_a_id)
    if msg is None or msg.conversa_id != conversa.id:
        return None
    return msg


async def responder_como_thaina(
    db: AsyncSession, conversa: Conversa, texto: str, responde_a_id: int | None = None
) -> None:
    """Envia a resposta da Thainá pelo WhatsApp e persiste com origem='thaina'.

    Com `responde_a_id`, a mensagem sai citando a outra (o "responder" do
    WhatsApp). Só dá pra citar mensagem que já tem wamid — as antigas, enviadas
    antes de passarmos a guardá-lo, não podem ser citadas: aí manda solta.
    """
    citada = await _citada(db, conversa, responde_a_id)
    resposta = await whatsapp_client.enviar_texto(
        conversa.numero_whatsapp,
        texto,
        responder_a=citada.whatsapp_message_id if citada else None,
    )
    await conversation.registrar_mensagem_enviada(
        db,
        conversa,
        texto=texto,
        origem="thaina",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
        responde_a_id=citada.id if citada else None,
    )
    await db.commit()


async def enviar_anexo_como_thaina(
    db: AsyncSession,
    conversa: Conversa,
    conteudo: bytes,
    mime: str,
    nome: str,
    legenda: str = "",
    responde_a_id: int | None = None,
) -> None:
    """Sobe o arquivo pra Meta, envia ao paciente e guarda cópia no banco (P5).

    Guardamos a cópia pela mesma razão do anexo recebido: o painel precisa
    mostrar o que foi enviado, e o `media_id` da Meta expira em 30 dias.
    """
    tipo = "image" if mime.startswith("image/") else "document"
    citada = await _citada(db, conversa, responde_a_id)

    media_id = await whatsapp_client.subir_midia(conteudo, mime, nome)
    resposta = await whatsapp_client.enviar_midia(
        conversa.numero_whatsapp,
        media_id,
        tipo,
        legenda=legenda or None,
        nome=nome,
        responder_a=citada.whatsapp_message_id if citada else None,
    )

    mensagem = await conversation.registrar_mensagem_enviada(
        db,
        conversa,
        texto=legenda or f"[{'imagem' if tipo == 'image' else 'documento'} enviado]",
        origem="thaina",
        tipo=tipo,
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
        responde_a_id=citada.id if citada else None,
    )
    db.add(
        Midia(
            mensagem_id=mensagem.id,
            mime=mime,
            nome_arquivo=nome,
            tamanho=len(conteudo),
            conteudo=conteudo,
        )
    )
    await db.commit()


async def assumir(db: AsyncSession, conversa: Conversa) -> None:
    """Thainá assume a conversa: passa para modo humano (bot para de responder).

    **Interrompe pesquisa e cobrança em curso.** Sem isso o botão mentia: os dois
    modos furam o portão do modo humano no webhook (decisão da Demanda D — a Sofia
    retoma o controle mesmo escalada), então "Assumir controle" deixava a conversa
    marcada como humana e a Sofia continuava respondendo por cima da Thainá. O
    único jeito de calá-la era esperar as 44h de prazo.

    A pesquisa interrompida grava o que já foi respondido (`finalizar` com
    `recusou=True` vira `avaliado` se houver resposta parcial) em vez de sumir.
    """
    from app.services import cobranca, pesquisa

    # Alguém assumiu: a escalada que esperava os dados perde o sentido.
    escalation.limpar_pendente(conversa)

    conversa.modo = "humano"
    # Quem assumiu já está na conversa: o "a Thainá já foi avisada" do
    # `_avisar_escalada_uma_vez` sairia por cima dela no meio do atendimento
    # (26/11: a Thainá respondendo e a Sofia entrando com o aviso). Conta como
    # já avisado; `devolver_ao_bot`/`arquivar` zeram para a próxima escalada.
    conversa.aviso_escalada_em = datetime.now(timezone.utc)

    if cobranca.em_cobranca(conversa):
        await cobranca.finalizar(db, conversa, "assumida")

    if pesquisa.em_pesquisa(conversa):
        avaliacao = await pesquisa.buscar_avaliacao(conversa)
        try:
            await pesquisa.finalizar(db, conversa, avaliacao or {}, recusou=True)
        except Exception as exc:  # noqa: BLE001 — assumir não pode falhar por isso
            logger.error("Não consegui encerrar a pesquisa da conversa %s: %s", conversa.id, exc)
            await pesquisa.limpar(db, conversa)

    await db.commit()


async def tem_mensagem_sem_resposta(db: AsyncSession, conversa: Conversa) -> bool:
    """A última mensagem da conversa é do paciente (ninguém respondeu ainda) e a
    janela de 24h está aberta. É quando "Devolver e responder" faz sentido
    (Thainá, 03/12/2026)."""
    from sqlalchemy import select

    from app.models import Mensagem
    from app.services import inicio_contato

    ultima = (
        await db.execute(
            select(Mensagem.direcao)
            .where(Mensagem.conversa_id == conversa.id)
            .order_by(Mensagem.criada_em.desc(), Mensagem.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ultima != "recebida":
        return False
    return inicio_contato.janela_aberta(await inicio_contato.janela_ate(db, conversa))


async def novidades(db: AsyncSession) -> dict:
    """Para o som e o contador do painel: quantas pendências há em Hoje e a
    marca da última mensagem recebida numa conversa que está com a equipe."""
    from sqlalchemy import func, select

    from app.models import Mensagem
    from app.services import hoje

    marca = (
        await db.execute(
            select(func.max(Mensagem.id))
            .join(Conversa, Mensagem.conversa_id == Conversa.id)
            .where(Mensagem.direcao == "recebida", Conversa.modo == "humano")
        )
    ).scalar_one_or_none()
    return {"pendencias": await hoje.contar_pendencias(db), "marca": marca or 0}


async def devolver_ao_bot(db: AsyncSession, conversa: Conversa) -> None:
    """Encerra o atendimento humano e devolve a conversa ao bot."""
    conversa.modo = "bot"
    # Zera o aviso de "a Thainá já foi avisada": se a conversa for escalada de
    # novo lá na frente, o paciente precisa receber o aviso outra vez.
    conversa.aviso_escalada_em = None
    # Devolver ao bot é o momento em que a Thainá terminou de tratar o que a fez
    # assumir. Sem fechar a escalada, a conversa fica excluída da pesquisa de
    # linha de base pra sempre (ver escalation.resolver_abertas).
    await escalation.resolver_abertas(db, conversa)
    await db.commit()


async def arquivar(db: AsyncSession, conversa: Conversa) -> None:
    """Arquiva a conversa: sai da lista padrão do painel, sem apagar nada.

    Se estava em modo humano, devolve ao bot: arquivada + humano seria uma
    armadilha (paciente escreve, bot mudo, Thainá não vê). Não mexe na
    cobrança: paciente arquivado continua na fila do acompanhamento.
    """
    conversa.arquivada_em = datetime.now(timezone.utc)
    conversa.modo = "bot"
    # Mesmo tratamento do `devolver_ao_bot`: arquivar também tira a conversa das
    # mãos da Thainá. Sem zerar o aviso, uma escalada futura cairia no
    # early-return de `_avisar_escalada_uma_vez` e o paciente ficaria em silêncio
    # TOTAL — nem a Sofia nem o aviso.
    conversa.aviso_escalada_em = None
    await escalation.resolver_abertas(db, conversa)
    await db.commit()


async def desarquivar(db: AsyncSession, conversa: Conversa) -> None:
    """Volta a conversa pra lista (clique por engano, ou o caso reabriu)."""
    conversa.arquivada_em = None
    await db.commit()


async def excluir_conversa(db: AsyncSession, conversa: Conversa) -> None:
    """Apaga a conversa e tudo ligado a ela (mídias, mensagens e escaladas).

    Usada pelo botão "Reiniciar conversa" (teste): como o `numero_whatsapp` é
    único, apagar a conversa libera o número pra começar do zero como paciente
    novo. Apaga os filhos explicitamente (portável: não depende do ON DELETE
    CASCADE do banco, que no SQLite do teste fica desligado por padrão).

    A ordem importa: mídia depende de mensagem. E a mídia **tem** que sair aqui,
    senão o anexo do paciente (dado de saúde) fica órfão no banco depois do
    "Reiniciar conversa".
    """
    msgs = select(Mensagem.id).where(Mensagem.conversa_id == conversa.id)
    await db.execute(delete(Midia).where(Midia.mensagem_id.in_(msgs)))
    await db.execute(delete(Mensagem).where(Mensagem.conversa_id == conversa.id))
    await db.execute(
        delete(MensagemProgramada).where(MensagemProgramada.conversa_id == conversa.id)
    )
    await db.execute(delete(Escalada).where(Escalada.conversa_id == conversa.id))
    await db.execute(delete(Conversa).where(Conversa.id == conversa.id))
    await db.commit()
