"""Cobrança da mensalidade depois da primeira sessão realizada (Demanda D).

Desenho fechado em grilling (08/08/2026). Os pontos que exigem ler mais de um
arquivo pra entender:

**O gatilho é `is_realizado`, não a pesquisa.** A Sofia pergunta ao Hamilton
(`status-primeira-consulta`) quem já teve a primeira consulta *realizada*. Isso é
deliberadamente diferente do gatilho da pesquisa, que é um signal disparado na
CRIAÇÃO da consulta e **ignora** `is_realizado` — ou seja, quem faltou à primeira
sessão recebe a pesquisa e **não** pode receber cobrança. Os dois sinais divergem
no mesmo registro; usar o da pesquisa cobraria quem não foi atendido.

**A pesquisa vem antes, por sequência e não por dependência.** Se há pesquisa em
curso, o tick pula a conversa e quem encadeia é `pesquisa.finalizar` chamando
`encadear()` no fim — respondida, recusada ou expirada, os três caminhos passam
por lá. Sem pesquisa em curso, a cobrança sai sozinha no tick. Nenhum dos dois
lados sabe do outro além dessa chamada.

**A Sofia retoma o controle mesmo em modo humano** (decisão do Paulo, contra a
minha recomendação). A primeira sessão é lançada dias depois de acontecer, então
colisão em tempo real com a Thainá é improvável; e o caso de borda — cobrar quem
escalou por `gratuidade` — resolve-se pela pessoa reagir e a Sofia escalar de
novo. Por isso o modo cobrança **tem** `escalar_para_thaina`: sem ela essa rede
de segurança não existe. O `modo` da conversa NÃO é alterado (a escalada aberta
continua valendo pra Thainá); quem abre exceção é o portão do webhook.

**Janela de 24h da Meta: convite, depois a cobrança** (Thainá, 30/11/2026). A
primeira sessão acontece dias depois da última mensagem do paciente, então a
janela quase sempre está fechada quando a cobrança vai sair, e fora dela texto
livre não chega. Fechada, a Sofia manda o template de início de contato (o mesmo
do botão "Iniciar contato" e das mensagens programadas) e marca
`cobranca_status='convite'`. Quando a pessoa responde, o webhook chama
`comecar_pela_resposta`, que revalida tudo e começa a cobrança naquele turno,
com a janela aberta. Mensagem que não sai, de um jeito ou de outro, **não some**:
marca `cobranca_status='sem_janela'` e aparece na fila "Pronto pra cobrança" do
/painel/acompanhamento. Vale pro lembrete também.

**O convite também tem relógio** (Thainá, 07/12/2026). Até ali o convite sem
resposta não tinha prazo: a pessoa ficava parada em "Pronto pra cobrança", sem
lembrete, fora da tela Hoje e fora do card "Sem pagamento" — a mensalidade
nunca era cobrada e ninguém era avisado. Agora segue o ritmo da cobrança: um
lembrete (o mesmo convite, porque a janela continua fechada) e, sem resposta,
encerra como `convite_sem_resposta`, que entra no card "Sem pagamento" como
qualquer cobrança que não fechou. Ver `_acompanhar_convites`.

**Quem chama a rodada** é o cron dos lembretes dos terapeutas, de 30 em 30
minutos (`/tasks/lembretes-terapeutas`), com prazo, porque o `/tasks/cobrancas`
nunca foi agendado no painel externo e a cobrança nunca rodou até 30/11/2026.
Abordagem nova só das 8h às 20h.

**A entrada é sempre a mensalidade cheia**, idêntica no Pix e no cartão — ver o
porquê em `pagamentos.criar_assinatura_mensalidade`.
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.services import (
    config_negocio,
    config_prompt,
    contrato,
    conversation,
    hamilton_client,
    links,
    llm_client,
    pagamentos,
    stripe_client,
    tools,
    whatsapp_client,
)
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)

# Prazo pra desistir de esperar resposta. Igual ao da pesquisa, de propósito: são
# a mesma conversa pro paciente, e dois relógios diferentes só confundiriam quem
# for ler o log depois. O lembrete é configurável (`cobranca_lembrete_horas`)
# porque tem que caber na janela de 24h; este não fala com ninguém, só encerra.
HORAS_ENCERRAMENTO = 44

# `cobranca_status` -> rótulo na fila do painel. É o que distingue "a Sofia cobrou
# e a pessoa sumiu" de "a Sofia nunca conseguiu falar" — sem isso a Thainá trataria
# os dois casos igual.
STATUS_LABELS = {
    "enviada": "Sofia cobrou, aguardando resposta",
    "cartao": "Escolheu cartão",
    "pix": "Escolheu Pix, aguardando comprovante",
    "comprovante": "Comprovante recebido",
    "indefinido": "Ficou de pensar",
    "escalada": "Escalou pra Thainá",
    "sem_resposta": "Não respondeu à cobrança",
    "sem_janela": "Fora da janela de 24h — precisa de contato manual",
    "erro_link": "Falha ao gerar o link de pagamento",
    "assumida": "Interrompida — a Thainá assumiu a conversa",
    "convite": "Convite enviado: a cobrança começa quando a pessoa responder",
    "convite_sem_resposta": "Não respondeu ao convite nem ao lembrete: a mensalidade não chegou a ser cobrada",
}

# Janela fechada: a Sofia mandou o convite e espera a resposta para cobrar.
CONVITE = "convite"
CONVITE_SEM_RESPOSTA = "convite_sem_resposta"
# Em `dados_coletados`: quando o convite saiu e quando saiu o lembrete dele. É
# deles que o relógio do convite conta (a cobrança em si ainda não começou, então
# `cobranca_iniciada_em` e `cobranca_lembrete_em` continuam vazios).
CHAVE_CONVITE = "cobranca_convite_em"
CHAVE_CONVITE_LEMBRETE = "cobranca_convite_lembrete_em"
# Depois do lembrete do convite, um dia inteiro para responder. No caminho
# normal (lembrete em `cobranca_lembrete_horas`, 20h) dá as mesmas 44h da
# cobrança.
HORAS_PRAZO_APOS_LEMBRETE = 24

# Abordagem nova (convite ou cobrança) só de dia, como o "em pouco tempo" da
# escalada (escalation.HORA_ABRE/HORA_FECHA). O cron roda de madrugada também.
HORA_ABRE, HORA_FECHA = 8, 20


class CobrancaError(Exception):
    """Falha ao montar ou conduzir a cobrança."""


def _agora() -> datetime:
    return datetime.now(timezone.utc)


def _aware(valor: datetime | None) -> datetime | None:
    """Datas vindas do SQLite voltam sem tzinfo; compará-las com aware estoura."""
    if valor is not None and valor.tzinfo is None:
        return valor.replace(tzinfo=timezone.utc)
    return valor


def em_cobranca(conversa: Conversa) -> bool:
    """A conversa está no modo cobrança (turno roda com o prompt de pagamento)."""
    return conversa.cobranca_iniciada_em is not None and conversa.cobranca_encerrada_em is None


def ja_abordada(conversa: Conversa) -> bool:
    """A Sofia já falou de mensalidade com esta pessoa alguma vez.

    Nunca é limpo. Diferente da pesquisa — cuja memória mora no `sofia_enviada_em`
    da `Avaliacao`, no Hamilton — aqui não existe registro do outro lado, então é
    esta coluna que impede a pessoa de ser cobrada de novo a cada tick do cron.
    """
    return conversa.cobranca_iniciada_em is not None


def convite_pendente(conversa: Conversa) -> bool:
    """A Sofia mandou o convite (janela fechada) e espera a resposta para cobrar."""
    return conversa.cobranca_status == CONVITE and conversa.cobranca_iniciada_em is None


def _data_em_dados(conversa: Conversa, chave: str) -> datetime | None:
    valor = (conversa.dados_coletados or {}).get(chave)
    if not valor:
        return None
    try:
        return _aware(datetime.fromisoformat(str(valor)))
    except ValueError:
        return None


def convite_enviado_em(conversa: Conversa) -> datetime | None:
    """Quando saiu o convite da cobrança (None se não houve ou se a data é ilegível)."""
    return _data_em_dados(conversa, CHAVE_CONVITE)


def e_parceria(conversa: Conversa) -> bool:
    """Paciente de parceria (prefeitura/convênio) nunca é cobrado.

    A flag vem do `is_parceria` da `Captacao` do Hamilton, gravada no cadastro por
    `webhook._validar_captacao` — nunca da palavra do modelo.
    """
    return bool((conversa.dados_coletados or {}).get("is_parceria"))


def valor_mensal(conversa: Conversa) -> int:
    """Quanto cobrar desta pessoa, em reais.

    O desconto que a Sofia autorizou na conversa (tool `oferecer_desconto`) tem
    precedência sobre o preço de tabela — senão ela prometeria um valor e cobraria
    outro, que é o pior erro possível numa cobrança.
    """
    dados = conversa.dados_coletados or {}
    # Clínica Allos tem mensalidade própria e não tem valor social: vem antes do
    # desconto, que só existe para a mensalidade padrão.
    if dados.get("clinica_allos"):
        return int(config_negocio.valor("preco_clinica_allos"))
    if conversa.desconto_valor:
        return int(conversa.desconto_valor)
    # Preço fechado da origem (ex.: Rede Cidadã), carimbado no cadastro. Sem
    # isto a pessoa era cadastrada com um valor e cobrada com outro.
    origem = dados.get("vlr_sessao_origem")
    if origem:
        try:
            return int(float(origem))
        except (TypeError, ValueError):
            logger.warning("Valor da origem ilegível na conversa %s; cobrando o padrão", conversa.id)
    return int(config_negocio.valor("preco_terapia_mensal"))


def chave_pix() -> str:
    return str(config_negocio.valor("chave_pix") or "").strip()


# --------------------------------------------------------------------------- #
# Prompt
# --------------------------------------------------------------------------- #


def montar_prompt(conversa: Conversa, link: str | None, contrato_dados: dict | None = None) -> str:
    """Prompt do modo cobrança: condução + os dados concretos desta pessoa.

    O prompt é editável em /painel/prompts; os valores (mensalidade, chave Pix,
    link, contrato) são injetados aqui porque mudam por paciente e por configuração.

    `contrato_dados` vazio = a Sofia não fala de contrato nesta conversa. É o que
    acontece com a feature desligada, com paciente de parceria, com neuro, e
    quando o Hamilton não respondeu — em todos esses casos o silêncio é o
    comportamento certo (ver `contrato.linhas_para_prompt`).
    """
    base = config_prompt.texto("prompt_cobranca")
    valor = valor_mensal(conversa)
    pix = chave_pix()
    nome = (conversa.dados_coletados or {}).get("nome_completo") or ""
    primeiro_nome = nome.split()[0] if nome else ""

    contexto = [
        "## Dados desta cobrança",
        f"- Mensalidade: R$ {valor}",
    ]
    if primeiro_nome:
        contexto.append(f"- Primeiro nome da pessoa: {primeiro_nome}")
    if link:
        contexto.append(f"- Link do cartão: {link}")
    else:
        contexto.append(
            "- Link do cartão: INDISPONÍVEL nesta conversa. NÃO invente um link e NÃO "
            "prometa mandar depois. Ofereça o Pix; se ela quiser cartão, escale pra coordenadora."
        )
    if pix:
        contexto.append(f"- Chave Pix (CNPJ): {pix}")
    else:
        contexto.append("- Pix: NÃO oferecido nesta conversa. Ofereça apenas o cartão.")

    contexto.extend(contrato.linhas_para_prompt(contrato_dados or {}))

    return f"{base}\n\n{chr(10).join(contexto)}"


# --------------------------------------------------------------------------- #
# Ciclo de vida
# --------------------------------------------------------------------------- #


async def _criar_link(db: AsyncSession, conversa: Conversa) -> str | None:
    """Gera a assinatura no Stripe e amarra ao paciente (`stripe_ref`).

    Falha aqui não cancela a cobrança: a Sofia ainda pode oferecer o Pix, e o
    status registra o problema pra Thainá gerar o link à mão pelo painel.
    """
    if not stripe_client.configurado():
        return None
    nome = (conversa.dados_coletados or {}).get("nome_completo") or conversa.numero_whatsapp
    try:
        resultado = await pagamentos.criar_assinatura_mensalidade(
            nome=nome,
            valor_mensal=valor_mensal(conversa),
            # Elo com o prontuário: é por ele que a contabilidade casa a
            # assinatura do Stripe com o paciente do Hamilton.
            paciente_id=conversa.paciente_hamilton_id,
        )
    except (pagamentos.ErroValidacao, stripe_client.StripeError) as exc:
        logger.error("Não consegui gerar o link de cobrança da conversa %s: %s", conversa.id, exc)
        return None
    # Só sobrescreve se ainda não houver vínculo: um paciente que já tem neuro
    # amarrado não pode perder essa referência por causa da mensalidade.
    if not conversa.stripe_ref:
        conversa.stripe_ref = resultado["ref"]
        await db.flush()
    return await links.encurtar(db, resultado["link"], conversa.id)


async def _janela_aberta(db: AsyncSession, conversa: Conversa, agora: datetime) -> bool:
    from app.services import inicio_contato

    return inicio_contato.janela_aberta(await inicio_contato.janela_ate(db, conversa), agora)


def _no_horario(agora: datetime) -> bool:
    hora = agora.astimezone(ZoneInfo("America/Sao_Paulo")).hour
    return HORA_ABRE <= hora < HORA_FECHA


def _marcar_sem_janela(conversa: Conversa, agora: datetime) -> None:
    conversa.cobranca_iniciada_em = agora
    conversa.cobranca_encerrada_em = agora
    conversa.cobranca_status = "sem_janela"


async def _mandar_convite(db: AsyncSession, conversa: Conversa) -> bool:
    """Manda o template de início de contato, com o primeiro nome, e o grava no
    histórico. Não faz commit. Devolve se saiu."""
    from app.services import inicio_contato

    template = inicio_contato.template_configurado()
    nome = inicio_contato._primeiro_nome(conversa)
    try:
        if not template:
            raise whatsapp_client.WhatsAppError("template de início de contato não configurado")
        resposta = await whatsapp_client.enviar_template(conversa.numero_whatsapp, template, [nome])
    except whatsapp_client.WhatsAppError as exc:
        logger.error("Convite da cobrança da conversa %s não saiu: %s", conversa.id, exc)
        return False
    await conversation.registrar_mensagem_enviada(
        db,
        conversa,
        inicio_contato.texto_do_convite(nome),
        origem="bot",
        tipo="template",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
    )
    return True


def _com_data(conversa: Conversa, chave: str, quando: datetime) -> dict:
    """Cópia de `dados_coletados` com a data gravada (o JSON só é salvo se a
    coluna receber um dict novo)."""
    return {**(conversa.dados_coletados or {}), chave: quando.isoformat()}


def _anotar_data(conversa: Conversa, chave: str, quando: datetime) -> None:
    conversa.dados_coletados = _com_data(conversa, chave, quando)


async def _convidar(db: AsyncSession, conversa: Conversa, agora: datetime) -> bool:
    """Janela fechada: manda o convite aprovado e espera a pessoa responder.

    Não cria link nem fala de dinheiro: o convite é o template de início de
    contato, com o primeiro nome. A cobrança de verdade sai na resposta
    (`comecar_pela_resposta`). Sem template configurado, ou com o envio
    recusado, o caso vai para a fila da Thainá como antes (`sem_janela`).
    """
    if not await _mandar_convite(db, conversa):
        _marcar_sem_janela(conversa, agora)
        await db.commit()
        return False
    conversa.cobranca_status = CONVITE
    _anotar_data(conversa, CHAVE_CONVITE, agora)
    await db.commit()
    logger.info("Cobrança da conversa %s: janela fechada, convite enviado", conversa.id)
    return True


async def iniciar(
    db: AsyncSession,
    conversa: Conversa,
    agora: datetime | None = None,
    historico: list[dict] | None = None,
) -> bool:
    """Manda a mensagem de cobrança e liga o modo cobrança.

    Com a janela de 24h fechada, manda o convite (`_convidar`) e para aí: a
    cobrança começa quando a pessoa responder. `historico` vem preenchido nesse
    caso, para a fala responder ao que ela disse.

    Só marca a conversa se a mensagem realmente saiu — mas, ao contrário da
    pesquisa, uma falha aqui **não** deixa o caso voltar no próximo tick em
    silêncio: marca `sem_janela` e joga pra fila da Thainá.
    """
    agora = agora or _agora()
    if not await _janela_aberta(db, conversa, agora):
        return await _convidar(db, conversa, agora)
    link = await _criar_link(db, conversa)
    # O contrato entra na MESMA mensagem que o pagamento: são a mesma decisão pra
    # o paciente (fechar). Separar em duas etapas de 44h cada empilharia ~4 dias
    # de abordagem depois de uma única sessão. Falha aqui devolve `{}` e a
    # cobrança segue normalmente sem falar de contrato.
    contrato_dados = await contrato.garantir(db, conversa, valor_mensal(conversa))

    try:
        resposta = await _turno(
            db,
            conversa,
            link,
            historico=list(historico or []),
            abertura=True,
            contrato_dados=contrato_dados,
        )
    except llm_client.LLMError as exc:
        logger.error("Não consegui gerar a fala da cobrança (conversa %s): %s", conversa.id, exc)
        return False

    if not await _enviar(db, conversa, resposta):
        _marcar_sem_janela(conversa, agora)
        await db.commit()
        logger.warning("Cobrança da conversa %s não saiu; foi pra fila da Thainá", conversa.id)
        return False

    conversa.cobranca_iniciada_em = agora
    conversa.cobranca_encerrada_em = None
    conversa.cobranca_status = "enviada" if link else "erro_link"
    await db.commit()
    return True


async def responder(db: AsyncSession, conversa: Conversa, numero: str) -> None:
    """Conduz um turno da cobrança (no lugar do turno normal do bot)."""
    link = await _link_atual(db, conversa)
    # Relê o estado a cada turno em vez de criar: se ela assinou entre uma
    # mensagem e outra, a Sofia precisa saber pra não mandar o link de novo. É
    # também a rede contra webhook perdido — a mesma que o GET do Hamilton faz.
    contrato_dados = await contrato.estado(db, conversa)
    historico = await conversation.carregar_historico(db, conversa)
    try:
        resposta = await _turno(
            db, conversa, link, historico=historico, contrato_dados=contrato_dados
        )
    except llm_client.LLMError:
        logger.error("LLM falhou no turno de cobrança da conversa %s", conversa.id)
        # Até 11/11/2026 isto era só `return`: a pessoa perguntava sobre o
        # pagamento e ficava sem resposta nenhuma. Mesmo aviso do acolhimento.
        from app.services import pesquisa

        await _enviar(db, conversa, pesquisa.RESPOSTA_INSTABILIDADE)
        return
    await _enviar(db, conversa, resposta)


async def finalizar(db: AsyncSession, conversa: Conversa, status: str) -> None:
    """Desliga o modo cobrança, registrando o desfecho pra fila do painel."""
    conversa.cobranca_encerrada_em = _agora()
    conversa.cobranca_status = status
    await db.commit()


async def encadear(db: AsyncSession, conversa: Conversa) -> bool:
    """Emenda a cobrança no fim da pesquisa, se esta pessoa deve ser cobrada.

    Chamado por `pesquisa.finalizar` nos três desfechos (respondida, recusada,
    expirada). Revalida tudo do zero — inclusive no Hamilton — porque a pesquisa
    dispara pra quem só teve a consulta *lançada*, e cobrança exige *realizada*.
    """
    if not await _elegivel(db, conversa):
        return False
    return await iniciar(db, conversa)


async def comecar_pela_resposta(db: AsyncSession, conversa: Conversa) -> bool:
    """A pessoa respondeu ao convite: a cobrança começa neste turno.

    Revalida tudo (a coordenação pode ter marcado como resolvida, uma pesquisa
    pode ter começado, o Hamilton pode ter desmarcado a sessão). Devolve se a
    cobrança começou; se não, o turno segue o caminho normal. Erro inesperado
    não pode deixar a pessoa sem resposta: desfaz, registra e devolve False (o
    convite continua valendo e a próxima mensagem tenta de novo).
    """
    if not convite_pendente(conversa):
        return False
    if not await _elegivel(db, conversa):
        conversa.cobranca_status = None
        await db.commit()
        return False
    try:
        historico = await conversation.carregar_historico(db, conversa)
        return await iniciar(db, conversa, historico=historico)
    except Exception:  # noqa: BLE001 — a mensagem da pessoa precisa de resposta
        logger.exception("Cobrança da conversa %s não começou na resposta ao convite", conversa.id)
        await db.rollback()
        await db.refresh(conversa)  # o rollback expira o objeto; o turno ainda o lê
        return False


async def desistir_do_convite(db: AsyncSession, conversa: Conversa, status: str) -> None:
    """A resposta ao convite foi crise ou coisa que a equipe precisa ver: a
    cobrança automática não acontece mais nesta conversa (fica com a equipe)."""
    agora = _agora()
    conversa.cobranca_iniciada_em = agora
    conversa.cobranca_encerrada_em = agora
    conversa.cobranca_status = status
    await db.commit()


# --------------------------------------------------------------------------- #
# Cron
# --------------------------------------------------------------------------- #


async def _elegivel(db: AsyncSession, conversa: Conversa) -> bool:
    """A pessoa deve receber cobrança automática agora?"""
    from app.services import pesquisa

    if not config_negocio.valor("cobranca_ativa"):
        return False
    if conversa.eh_terapeuta:
        return False  # ver services/contato.py
    if ja_abordada(conversa) or e_parceria(conversa):
        return False
    if conversa.arquivada_em is not None or conversa.cobranca_resolvida_em is not None:
        return False
    if conversa.paciente_hamilton_id is None:
        return False
    if pesquisa.em_pesquisa(conversa) or pesquisa.convite_pendente(conversa):
        return False  # a pesquisa encadeia a cobrança quando terminar
    try:
        status = await hamilton_client.get_hamilton_client().status_primeira_consulta(
            [conversa.paciente_hamilton_id]
        )
    except hamilton_client.HamiltonError as exc:
        logger.error("Não consegui checar a 1ª consulta da conversa %s: %s", conversa.id, exc)
        return False
    return bool(status.get(conversa.paciente_hamilton_id, {}).get("primeira_consulta_realizada"))


async def rodar_cobrancas(
    db: AsyncSession,
    agora: datetime | None = None,
    prazo: float | None = None,
    prazo_ia: float | None = None,
) -> dict:
    """Tick do cron: aborda quem já teve a 1ª sessão e acompanha quem foi abordado.

    `prazo` e `prazo_ia` são instantes de `time.monotonic()`: passado o
    primeiro, não aborda mais ninguém nesta rodada; passado o segundo, não
    começa cobrança que precise do modelo (convite, que é rápido, ainda sai).
    Quem fica para trás é abordado na rodada seguinte. Sem eles, sem limite.
    """
    agora = agora or _agora()
    if not config_negocio.valor("cobranca_ativa"):
        logger.info("Cobrança desligada no painel; nada a fazer")
        return {
            "enviadas": 0,
            "convites": 0,
            "lembretes": 0,
            "encerradas": 0,
            "lembretes_convite": 0,
            "convites_encerrados": 0,
        }

    abordagens = {"enviadas": 0, "convites": 0}
    if _no_horario(agora):
        abordagens = await _iniciar_pendentes(db, agora, prazo, prazo_ia)
    acompanhamento = await _acompanhar_em_curso(db, agora)
    convites = await _acompanhar_convites(db, agora, prazo)
    resumo = {**abordagens, **acompanhamento, **convites}
    logger.info("Cobranças: %s", resumo)
    return resumo


# Por rodada, no máximo uma cobrança que chama o modelo: são alguns segundos de
# OpenAI e de Stripe, e a rodada divide os 30s do cron com os lembretes.
ABORDAGENS_COM_IA_POR_RODADA = 1


def _passou(prazo: float | None) -> bool:
    return prazo is not None and time.monotonic() >= prazo


async def _iniciar_pendentes(
    db: AsyncSession,
    agora: datetime,
    prazo: float | None = None,
    prazo_ia: float | None = None,
) -> dict:
    """Aborda quem já teve a primeira consulta realizada e ainda não foi cobrado.

    O filtro pesado (SQL) roda antes; o Hamilton só é consultado pra quem sobrou,
    numa chamada só — o endpoint aceita a lista inteira de ids. Quem já recebeu
    o convite e não respondeu não recebe outro.
    """
    from app.services import pesquisa

    candidatas = (
        (
            await db.execute(
                select(Conversa).where(
                    Conversa.paciente_hamilton_id.is_not(None),
                    Conversa.cobranca_iniciada_em.is_(None),
                    Conversa.cobranca_resolvida_em.is_(None),
                    Conversa.arquivada_em.is_(None),
                    Conversa.eh_terapeuta.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    candidatas = [
        c
        for c in candidatas
        if not e_parceria(c)
        and not pesquisa.em_pesquisa(c)
        and not convite_pendente(c)
        # A pesquisa vem antes: com o convite dela na rua, a cobrança espera
        # (a pesquisa encadeia a cobrança quando termina).
        and not pesquisa.convite_pendente(c, agora)
    ]
    resumo = {"enviadas": 0, "convites": 0}
    if not candidatas:
        return resumo

    try:
        status = await hamilton_client.get_hamilton_client().status_primeira_consulta(
            [c.paciente_hamilton_id for c in candidatas]
        )
    except hamilton_client.HamiltonError as exc:
        logger.error("Hamilton fora do ar; nenhuma cobrança nesta rodada: %s", exc)
        return resumo

    com_ia = 0
    for conversa in candidatas:
        if _passou(prazo):
            break
        info = status.get(conversa.paciente_hamilton_id) or {}
        if not info.get("primeira_consulta_realizada"):
            continue
        if await _janela_aberta(db, conversa, agora):
            # Vai chamar o modelo e o Stripe: só uma por rodada, e só no começo dela.
            if com_ia >= ABORDAGENS_COM_IA_POR_RODADA or _passou(prazo_ia):
                continue
            com_ia += 1
        if await iniciar(db, conversa, agora):
            chave = "convites" if conversa.cobranca_status == CONVITE else "enviadas"
            resumo[chave] += 1
    return resumo


async def _acompanhar_em_curso(db: AsyncSession, agora: datetime) -> dict:
    """Lembrete único e encerramento por prazo das cobranças em aberto."""
    horas_lembrete = int(config_negocio.valor("cobranca_lembrete_horas"))
    conversas = (
        (
            await db.execute(
                select(Conversa).where(
                    Conversa.cobranca_iniciada_em.is_not(None),
                    Conversa.cobranca_encerrada_em.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    lembretes = encerradas = 0
    for conversa in conversas:
        inicio = _aware(conversa.cobranca_iniciada_em) or agora
        decorrido = agora - inicio
        if decorrido >= timedelta(hours=HORAS_ENCERRAMENTO):
            await finalizar(db, conversa, "sem_resposta")
            encerradas += 1
        elif decorrido >= timedelta(hours=horas_lembrete) and conversa.cobranca_lembrete_em is None:
            if await _mandar_lembrete(db, conversa, agora):
                lembretes += 1
    return {"lembretes": lembretes, "encerradas": encerradas}


async def _mandar_lembrete(db: AsyncSession, conversa: Conversa, agora: datetime) -> bool:
    """Lembrete único, texto fixo e sem LLM.

    Sem LLM de propósito: é uma mensagem sobre dinheiro mandada pra quem não
    respondeu, e o espaço pra ela sair diferente do combinado não compensa o
    ganho de naturalidade.
    """
    texto = (
        "Oi! Só passando pra lembrar do pagamento da mensalidade, pra garantir "
        "sua vaga na agenda. Se tiver qualquer dúvida ou se esse não for um bom "
        "momento, me fala que a gente vê junto."
    )
    # O contrato entra no lembrete só se ainda estiver pendente — repetir o link
    # pra quem já assinou é o tipo de erro que faz a pessoa desconfiar da
    # mensagem inteira. Falha ao consultar devolve `{}` e o lembrete sai sem ele.
    dados_contrato = await contrato.estado(db, conversa)
    if dados_contrato.get("status") == contrato.PENDENTE and dados_contrato.get("link"):
        texto += (
            f"\n\nE o contrato ainda está te esperando pra assinar, se quiser dar "
            f"uma olhada: {dados_contrato['link']}"
        )
    if not await _enviar(db, conversa, texto):
        await finalizar(db, conversa, "sem_janela")
        return False
    conversa.cobranca_lembrete_em = agora
    await db.commit()
    return True


async def _acompanhar_convites(
    db: AsyncSession, agora: datetime, prazo: float | None = None
) -> dict:
    """Lembrete único e prazo do convite mandado com a janela fechada.

    Passadas `cobranca_lembrete_horas` sem resposta, a Sofia manda o convite de
    novo (é o único texto que sai com a janela fechada), só no horário de
    abordar. Sem resposta um dia depois do lembrete, encerra como
    `convite_sem_resposta`: daí em diante é uma cobrança que não fechou, e em
    `sem_pagamento.DIAS_DEPOIS` dias a pessoa aparece no card "Sem pagamento".

    O prazo conta do lembrete, e não do convite, para ninguém ser encerrado sem
    ter recebido o lembrete: nem o convite que saiu antes desta regra existir,
    nem o que esperou a manhã para ser lembrado. Quem não deve receber lembrete
    (resolvido, arquivado, terapeuta) encerra nas 44h do convite, sem mensagem.
    """
    horas_lembrete = int(config_negocio.valor("cobranca_lembrete_horas"))
    conversas = (
        (
            await db.execute(
                select(Conversa).where(
                    Conversa.cobranca_status == CONVITE,
                    Conversa.cobranca_iniciada_em.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    lembretes = encerrados = 0
    for conversa in conversas:
        enviado = convite_enviado_em(conversa)
        if enviado is None:
            # Convite sem data (não deveria existir): o relógio começa agora.
            await _gravar_sem_mexer_na_lista(
                db, conversa, dados_coletados=_com_data(conversa, CHAVE_CONVITE, agora)
            )
            continue
        lembrete = _data_em_dados(conversa, CHAVE_CONVITE_LEMBRETE)
        pode_lembrar = (
            conversa.cobranca_resolvida_em is None
            and conversa.arquivada_em is None
            and not conversa.eh_terapeuta
        )
        if lembrete is None and pode_lembrar:
            if (
                agora - enviado >= timedelta(hours=horas_lembrete)
                and _no_horario(agora)
                and not _passou(prazo)
                and await _lembrar_convite(db, conversa, agora)
            ):
                lembretes += 1
            continue
        if lembrete is not None:
            vence = lembrete + timedelta(hours=HORAS_PRAZO_APOS_LEMBRETE)
        else:
            vence = enviado + timedelta(hours=HORAS_ENCERRAMENTO)
        if agora >= vence and await _encerrar_convite(db, conversa, enviado, agora):
            encerrados += 1
    return {"lembretes_convite": lembretes, "convites_encerrados": encerrados}


async def _lembrar_convite(db: AsyncSession, conversa: Conversa, agora: datetime) -> bool:
    """Manda o convite de novo, uma vez. A data fica gravada mesmo se o envio
    falhar: lembrete é um só, e o prazo segue contando dele."""
    saiu = await _mandar_convite(db, conversa)
    if saiu:
        _anotar_data(conversa, CHAVE_CONVITE_LEMBRETE, agora)
        await db.commit()
        logger.info("Cobrança da conversa %s: lembrete do convite enviado", conversa.id)
    else:
        await _gravar_sem_mexer_na_lista(
            db, conversa, dados_coletados=_com_data(conversa, CHAVE_CONVITE_LEMBRETE, agora)
        )
    return saiu


async def _encerrar_convite(
    db: AsyncSession, conversa: Conversa, enviado: datetime, agora: datetime
) -> bool:
    """Convite sem resposta no prazo: fecha como cobrança que não fechou.

    `cobranca_iniciada_em` recebe a data do convite (a Sofia abordou a pessoa,
    e é o que impede um convite novo). O `WHERE` repete o estado esperado: se a
    pessoa respondeu e a cobrança começou entre a leitura e aqui, nada muda.
    """
    resultado = await db.execute(
        update(Conversa)
        .where(
            Conversa.id == conversa.id,
            Conversa.cobranca_status == CONVITE,
            Conversa.cobranca_iniciada_em.is_(None),
        )
        .values(
            cobranca_iniciada_em=enviado,
            cobranca_encerrada_em=agora,
            cobranca_status=CONVITE_SEM_RESPOSTA,
            atualizada_em=Conversa.atualizada_em,
        )
    )
    await db.commit()
    await db.refresh(conversa)
    if resultado.rowcount:
        logger.info("Cobrança da conversa %s: convite sem resposta, encerrado", conversa.id)
    return bool(resultado.rowcount)


async def _gravar_sem_mexer_na_lista(db: AsyncSession, conversa: Conversa, **valores) -> None:
    """UPDATE explícito: pelo ORM, o `onupdate` de `atualizada_em` jogaria a
    conversa para o topo da lista de conversas sem a pessoa ter feito nada."""
    await db.execute(
        update(Conversa)
        .where(Conversa.id == conversa.id)
        .values(**valores, atualizada_em=Conversa.atualizada_em)
    )
    await db.commit()
    await db.refresh(conversa)


# --------------------------------------------------------------------------- #
# Turno
# --------------------------------------------------------------------------- #


async def _link_atual(db: AsyncSession, conversa: Conversa) -> str | None:
    """Recupera o link de pagamento já criado pra esta conversa, encurtado.

    O `stripe_ref` guarda o id (`plink_...` hoje; `cs_...` no que foi criado antes
    da troca de Checkout Session por Payment Link) e a URL fica no Stripe. Buscar
    ao vivo evita guardar uma segunda cópia que poderia divergir — e é o que faz a
    Sofia repetir o MESMO link nos turnos seguintes em vez de gerar outro.

    O encurtamento é idempotente por destino, então o slug também é o mesmo em
    todos os turnos: a pessoa não recebe dois endereços diferentes pro mesmo
    pagamento.
    """
    ref = (conversa.stripe_ref or "").strip()
    url = None
    try:
        if ref.startswith("plink_"):
            url = (await stripe_client.obter_payment_link(ref)).get("url")
        elif ref.startswith("cs_"):
            # Legado: a URL da Session morre 24h depois de criada. Se já venceu,
            # é melhor não ter link (a Sofia oferece o Pix) que mandar um morto.
            sessao = await stripe_client.obter_checkout_session(ref)
            url = None if sessao.get("status") == "expired" else sessao.get("url")
        elif ref.startswith("https://buy.stripe.com/"):
            url = ref
    except stripe_client.StripeError:
        logger.warning("Não recuperei o link de pagamento da conversa %s", conversa.id)
    return await links.encurtar(db, url, conversa.id) if url else None


async def _turno(
    db: AsyncSession,
    conversa: Conversa,
    link: str | None,
    historico: list[dict],
    abertura: bool = False,
    contrato_dados: dict | None = None,
) -> str:
    """Uma geração do modelo com o prompt de cobrança, com tool calling."""
    from app.routers import webhook

    mensagens = list(historico)
    if abertura:
        mensagens.append(
            {
                "role": "system",
                "content": (
                    "[Aviso do sistema: a primeira sessão desta pessoa já aconteceu. "
                    "Abra o assunto da mensalidade agora, pela primeira vez. Você já "
                    "conhece esta pessoa — NÃO se reapresente e NÃO recomece um "
                    "atendimento. Se a conversa anterior terminou em outro assunto, "
                    "faça a transição com naturalidade antes de falar de pagamento.]"
                    + (
                        " [A janela do WhatsApp estava fechada: a pessoa recebeu só um "
                        "convite curto da equipe da Allos e acabou de responder. Responda "
                        "ao que ela disse, em poucas palavras, e então abra o assunto.]"
                        if historico
                        else ""
                    )
                ),
            }
        )
    system_prompt = montar_prompt(conversa, link, contrato_dados)
    cliente = llm_client.get_llm_client()
    resposta = await cliente.gerar_resposta(
        mensagens, tools=tools.TOOLS_COBRANCA, system_prompt=system_prompt
    )
    if not resposta.tool_calls:
        texto = resposta.texto or ""
        await _escalar_se_prometeu(db, conversa, texto)
        return texto

    escalou = False
    resultados = []
    for tc in resposta.tool_calls:
        if tc.name == tools.REGISTRAR_FORMA_PAGAMENTO:
            resultados.append((tc, await _registrar_forma(db, conversa, tc)))
        else:
            # Escalada (e qualquer outra tool compartilhada) reusa o handler do
            # webhook, pra não existirem dois caminhos de escalar com regras
            # diferentes. Escalar encerra o modo cobrança: quem conduz agora é a Thainá.
            resultados.append((tc, await webhook._executar_tool(db, conversa, tc)))
            if tc.name == tools.ESCALAR_PARA_THAINA:
                escalou = True
                await finalizar(db, conversa, "escalada")

    assistant_msg = {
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
    tool_msgs = [
        {
            "role": "tool",
            "tool_call_id": tc.id,
            "content": json.dumps(res, ensure_ascii=False),
        }
        for tc, res in resultados
    ]
    # O `system_prompt` PRECISA ir de novo: sem ele o modelo cairia no prompt de
    # acolhimento no meio de uma cobrança.
    final = await cliente.gerar_resposta(
        [*mensagens, assistant_msg, *tool_msgs], system_prompt=system_prompt
    )
    texto = final.texto or resposta.texto or ""
    if not escalou:
        await _escalar_se_prometeu(db, conversa, texto)
    return texto


async def _escalar_se_prometeu(db: AsyncSession, conversa: Conversa, texto: str) -> None:
    """Rede de proteção: a fala prometeu a Thainá e o modelo não chamou a tool.

    Mesmo efeito da tool `escalar_para_thaina` neste modo: registra a escalada,
    alerta e encerra a cobrança — quem conduz a partir daqui é a Thainá.
    """
    from app.services import escalation

    if await escalation.garantir_escalada_prometida(db, conversa, texto):
        await finalizar(db, conversa, "escalada")


async def _registrar_forma(db: AsyncSession, conversa: Conversa, tc) -> dict:
    """Anota a forma de pagamento escolhida. NÃO encerra o modo cobrança.

    A pessoa costuma escolher e emendar uma dúvida ("consigo mudar depois?"); sair
    do modo aqui jogaria essa dúvida no prompt de acolhimento, que é um roteiro de
    qualificação de lead novo — e tem `oferecer_desconto` disponível.
    """
    forma = str((tc.arguments or {}).get("forma") or "").strip().lower()
    if forma not in ("cartao", "pix", "indefinido"):
        return {"status": "invalida"}
    conversa.cobranca_status = forma
    await db.commit()
    return {"status": "registrada", "forma": forma}


async def _enviar(db: AsyncSession, conversa: Conversa, texto: str | None) -> bool:
    """Envia a fala da cobrança em bolhas, persistindo cada uma.

    Importado aqui dentro porque o router do webhook importa este módulo: no topo
    do arquivo daria import circular.
    """
    if not texto or not texto.strip():
        return False
    from app.routers import webhook

    try:
        await webhook._enviar_em_bolhas(db, conversa, conversa.numero_whatsapp, texto)
    except whatsapp_client.WhatsAppError:
        logger.error(
            "Não consegui falar com o número %s na cobrança",
            mascarar_telefone(conversa.numero_whatsapp),
        )
        return False
    return True
