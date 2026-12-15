"""Agendador: quando sai o lembrete da etapa e a retomada combinada, e quais já venceram;
e a volta do relógio interno (`rodar_relogio`, chamada a cada minuto por `relogio_interno`).

Em cada volta, no máximo uma ação por conversa: a resposta à conferência de vaga das faixas
(5 minutos depois do toque), a reconferência do comprovante, a consulta da mensalidade aberta,
a pendência de quem pagou e não terminou, as retomadas da decisão e o lembrete da etapa. O que
já saiu fica marcado no estado (`lembrete_etapa_em` e campos com "_"), para não sair de novo.
Tudo no fuso de São Paulo (`relogios.md`; especificação do núcleo, Lembrete a quem parou de
responder e Retomada combinada; da terapia, etapas 6, 9 e 11).
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session
from app.models import Conversa
from app.services import config_negocio, contato, conversation, inicio_contato, serializacao, whatsapp_client
from app.services.hamilton_client import HamiltonError
from app.sofia2 import (
    acompanhamento,
    aviso_decisao,
    cobranca_hamilton,
    confirmacao,
    faixas,
    horario,
    modo_equipe,
    modo_paciente,
    objecoes,
    pagamento_dados,
    relogio,
    turno,
)
from app.sofia2 import estado as est
from app.sofia2.efeito import Botoes, Contexto, Efeito
from app.sofia2.etapas import FLUXOS, Etapa, etapa_de
from app.sofia2.identificacao_descoberta import OUTRA
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

ESPERA_LEMBRETE = timedelta(hours=23)
JANELA_WHATSAPP = timedelta(hours=24)
HORA_FALLBACK = time(18)
DIA_DO_SALARIO = 10
# O mais cedo que um lembrete pode vencer é 11 h depois da mensagem (às 18h, quando as
# 23 h caem de madrugada); serve só para o banco descartar o que certamente não venceu.
_MAIS_CEDO = timedelta(hours=11)
_TETO_POR_CHAMADA = 200
RETOMADA_1 = timedelta(minutes=40)
CONSULTA_DA_MENSALIDADE = timedelta(minutes=2)
MODELO_PAGAMENTO_RECEBIDO = "pagamento_recebido"

logger = logging.getLogger(__name__)

Retomada = Literal["amanha", "semana", "mes", "dia"]
Falas = list[tuple[str, Botoes | None]]


@dataclass(frozen=True)
class Vencido:
    conversa_id: int
    tipo: Literal["lembrete", "retomada"]
    em: datetime


def _com_fuso(momento: datetime) -> datetime:
    """O SQLite dos testes devolve datas sem fuso (gravadas em UTC); o Postgres, com."""
    return momento if momento.tzinfo else momento.replace(tzinfo=UTC)


def momento_do_lembrete(ultima_mensagem: datetime) -> datetime:
    """23 h depois da última mensagem; se cair das 22h (inclusive) às 6h (exclusive), às 18h
    mais próxima antes disso (22h-24h: o mesmo dia; 0h-6h: o dia anterior), que ainda está
    na janela de 24 h e depois da mensagem."""
    momento = (ultima_mensagem + ESPERA_LEMBRETE).astimezone(relogio.FUSO)
    if momento.time() >= time(22):
        return datetime.combine(momento.date(), HORA_FALLBACK, tzinfo=relogio.FUSO)
    if momento.time() < time(6):
        return datetime.combine(momento.date() - timedelta(days=1), HORA_FALLBACK, tzinfo=relogio.FUSO)
    return momento


def momento_da_retomada(
    respondeu_em: datetime, quando: Retomada, dia: date | None = None
) -> datetime:
    """Quando sai a retomada combinada. `quando="dia"` usa o `dia` que a pessoa escreveu
    (fim de semana vale); nos outros, quem escolhe a data é a Sofia e o fim de semana passa
    para a segunda-feira. No horário em que a pessoa respondeu; fora das 9h-21h, às 18h."""
    respondeu_em = respondeu_em.astimezone(relogio.FUSO)
    hoje = respondeu_em.date()
    if quando == "dia":
        alvo = dia
    else:
        if quando == "amanha":
            alvo = hoje + timedelta(days=1)
        elif quando == "semana":
            alvo = hoje + timedelta(days=7)
        else:
            ano, mes = (hoje.year + 1, 1) if hoje.month == 12 else (hoje.year, hoje.month + 1)
            alvo = date(ano, mes, DIA_DO_SALARIO)
        if alvo.weekday() >= 5:
            alvo += timedelta(days=7 - alvo.weekday())
    momento = datetime.combine(alvo, respondeu_em.timetz())
    return momento if relogio.pode_enviar(quando=momento) else datetime.combine(
        alvo, HORA_FALLBACK, tzinfo=relogio.FUSO
    )


def lembrete_bloqueado(estado: EstadoConversa, etapa: Etapa | None) -> bool:
    """Quando o lembrete não sai: conversa na coordenadora, retomada combinada marcada,
    "não vou seguir", etapa sem pergunta pendente (ou desconhecida) ou lembrete já enviado."""
    return bool(
        estado.na_coordenadora_desde
        or estado.retomada_em
        or estado.nao_vai_seguir_em
        or estado.lembrete_etapa_em
        or not etapa
        or not etapa.pergunta_pendente
    )


async def vencidos(
    db: AsyncSession,
    agora: datetime | None = None,
    fluxos: Mapping[str, Mapping[str, Etapa]] = FLUXOS,
) -> list[Vencido]:
    """Conversas com lembrete ou retomada vencidos, do mais antigo ao mais novo; não envia.

    Lembrete que já passou da janela de 24 h não vem: sem modelo da Meta não há como enviá-lo.
    A retomada combinada também espera a conversa sair da coordenadora."""
    agora = (agora or relogio.agora()).astimezone(UTC)
    estados = (
        await db.execute(
            select(EstadoConversa)
            .where(
                EstadoConversa.na_coordenadora_desde.is_(None),
                (EstadoConversa.retomada_em <= agora)
                | (
                    EstadoConversa.retomada_em.is_(None)
                    & EstadoConversa.lembrete_etapa_em.is_(None)
                    & EstadoConversa.nao_vai_seguir_em.is_(None)
                    & (EstadoConversa.ultima_mensagem_em <= agora - _MAIS_CEDO)
                    & (EstadoConversa.ultima_mensagem_em > agora - JANELA_WHATSAPP)
                ),
            )
            .order_by(EstadoConversa.ultima_mensagem_em)
            .limit(_TETO_POR_CHAMADA)
        )
    ).scalars()
    achados = []
    for e in estados:
        if e.retomada_em:
            achados.append(Vencido(e.conversa_id, "retomada", _com_fuso(e.retomada_em)))
            continue
        ultima = _com_fuso(e.ultima_mensagem_em)
        em = momento_do_lembrete(ultima)
        if not lembrete_bloqueado(e, etapa_de(e, fluxos)) and em <= agora:
            achados.append(Vencido(e.conversa_id, "lembrete", em))
    return sorted(achados, key=lambda v: v.em)


def _quando(campos: dict, chave: str) -> datetime | None:
    valor = campos.get(chave)
    return _com_fuso(datetime.fromisoformat(valor)) if valor else None


def _sem_lembrete(estado: EstadoConversa) -> bool:
    """Quando o lembrete (e as retomadas da decisão) não saem; a coordenadora fica de fora
    antes, em `_cuidar`."""
    return bool(estado.retomada_em or estado.nao_vai_seguir_em)


def _com_nome(bolha: str, nome: str | None) -> str:
    """Sem o nome, "Oi, {{nome}}!" vira "Oi!" e "{{nome}}, ficou" vira "Ficou"."""
    if nome:
        return bolha.replace("{{nome}}", nome.split()[0])
    bolha = bolha.replace(", {{nome}}!", "!")
    return re.sub(r"^\{\{nome\}\}, (\w)", lambda m: m[1].upper(), bolha)


def _fala(nome: str, estado: EstadoConversa, **valores) -> tuple[str, Botoes | None]:
    """O texto fixo com os botões dele; com duas citações, a segunda é para outra pessoa."""
    texto = textos()[nome]
    bolha = texto.bolhas[1 if len(texto.bolhas) > 1 and estado.para_quem == OUTRA else 0]
    bolha = _com_nome(bolha, estado.nome)
    valores.setdefault("paciente", estado.campos_fluxo.get("paciente"))
    for marcador, valor in valores.items():
        bolha = bolha.replace(f"{{{{{marcador}}}}}", str(valor))
    return bolha, [(b, b) for b in texto.botoes] or None


def _versao_da_frase(estado: EstadoConversa, nome: str) -> str:
    """A versão com a frase "ajudo mesmo fora da Allos" enquanto ela a ouviu menos de duas
    vezes; com a frase, o [Opções fora da Allos] desta mensagem sai sem ela."""
    if objecoes._ouviu_a_frase(estado):
        return f"{nome}_sem_frase"
    objecoes._contar_frase(estado)
    est.registrar_campos(
        estado, **{objecoes.FRASE_ACABOU_DE_SAIR: relogio.agora().isoformat()}
    )
    return nome


def _falas_do_lembrete(estado: EstadoConversa) -> Falas | None:
    """O lembrete da etapa em que ela parou; None sem pergunta pendente."""
    campos = estado.campos_fluxo
    if estado.fluxo is None:
        return [_fala("lembrete.geral", estado)]
    if estado.fluxo != "terapia":
        return None
    etapa = estado.etapa
    if etapa == "aviso":
        return [
            _fala("lembrete.geral", estado),
            aviso_decisao._texto_do_aviso(estado, "aviso.escolha"),
        ]
    if etapa == "descoberta":
        return [_fala("lembrete.geral", estado)]
    if etapa == "objecoes":
        if campos.get("_pitch_feito"):
            return [_fala("valor.lembrete_fechamento", estado)]
        if campos.get("_ouviu_fora") and not campos.get("objecoes"):
            return [_fala("valor.lembrete_motivo", estado)]
        texto, botoes = _fala(_versao_da_frase(estado, "objecoes.lembrete"), estado)
        if estado.para_quem == OUTRA:
            texto = texto.replace(
                "onde você vai começar sua terapia",
                f"onde {campos.get('paciente')} vai começar a terapia",
            )
        return [(texto, botoes)]
    if etapa == "faixas":
        if campos.get("fila") or campos.get("_verificar_faixa_em") or campos.get("faixa") == 100:
            return None
        nome = "valor.lembrete_faixas" if campos.get("_pitch_feito") else "valor.lembrete_motivo"
        return [_fala(nome, estado)]
    if etapa == "pagamento":
        if link := campos.get("_link_pagamento"):
            return [_fala("pagamento.lembrete_link", estado, link=link)]
        return [_fala("pagamento.lembrete_forma", estado, valor=campos.get("valor"))]
    if etapa == "dados":
        return [
            _fala("dados.lembrete", estado),
            *pagamento_dados._proximo_dado(estado).falas,
        ]
    if etapa == "horario":
        if opcoes := campos.get("_opcoes_horario"):
            texto, _ = _fala("horario.lembrete_lista", estado)
            return [(texto, [(f"hor_{i}", horario._rotulo(o)) for i, o in enumerate(opcoes)])]
        return [_fala("horario.lembrete_disponibilidade", estado)]
    return None


def _momento_do_lembrete_da_etapa(estado: EstadoConversa, ultima: datetime) -> datetime:
    """A regra das 23 h; no pagamento das faixas, no máximo às 18h do dia em que a reserva vence."""
    momento = momento_do_lembrete(ultima)
    reserva = estado.campos_fluxo.get("reserva")
    if estado.etapa == "pagamento" and reserva and estado.campos_fluxo.get("faixa"):
        vence = datetime.fromisoformat(reserva["ate"]).astimezone(relogio.FUSO).date()
        momento = min(momento, datetime.combine(vence, HORA_FALLBACK, tzinfo=relogio.FUSO))
    return momento


async def _responder_faixa(ctx: Contexto, ate: datetime | None, agora: datetime) -> Falas | None:
    quando = _quando(ctx.estado.campos_fluxo, "_verificar_faixa_em")
    if not quando or quando > agora:
        return None
    efeito = await faixas.responder_verificacao(ctx, agora)
    return await turno.aplicar_efeito(ctx, efeito, "responder_verificacao")


async def _reconferir_mensalidade(
    ctx: Contexto, ate: datetime | None, agora: datetime
) -> Falas | None:
    """Modo paciente: 15 min depois de "paguei" (`modo_paciente.conferir_pagamento`)."""
    quando = _quando(ctx.estado.campos_fluxo, "_reconferir_mensalidade_em")
    if not quando or quando > agora:
        return None
    efeito = await modo_paciente.reconferir_mensalidade(ctx)
    return await turno.aplicar_efeito(ctx, efeito, "reconferir_mensalidade")


async def _conferir_pagamento(ctx: Contexto, ate: datetime | None, agora: datetime) -> Falas | None:
    """A reconferência do comprovante (15 min) e, na etapa do pagamento, a consulta da
    mensalidade a cada 2 min: a Sofia não recebe aviso do Asaas. Caiu com a janela fechada,
    sai o modelo `pagamento_recebido`, só das 9h às 21h."""
    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    reconferir = _quando(campos, "_reconferir_pagamento_em")
    if reconferir and reconferir <= agora:
        efeito = await pagamento_dados.reconferir_pagamento(ctx)
        return await turno.aplicar_efeito(ctx, efeito, "reconferir_pagamento")
    consultada = _quando(campos, "_mensalidade_consultada_em")
    janela = inicio_contato.janela_aberta(ate, agora)
    if (
        estado.etapa != "pagamento"
        or not campos.get("_mensalidade")
        or campos.get("pagamento") == "confirmado"
        or (consultada and consultada + CONSULTA_DA_MENSALIDADE > agora)
        or not (janela or relogio.pode_enviar(quando=agora))
    ):
        return None
    est.registrar_campos(estado, _mensalidade_consultada_em=agora.isoformat())
    try:
        situacao = await cobranca_hamilton.consultar_mensalidade(
            ctx.hamilton, campos["_mensalidade"]
        )
    except HamiltonError:
        return []
    if not situacao["pago"]:
        return []
    falas = await turno.aplicar_efeito(
        ctx, await pagamento_dados.confirmar_pagamento(ctx), "confirmar_pagamento"
    )
    if janela:
        return falas
    est.registrar_campos(estado, _pagamento_recebido_em=agora.isoformat())
    await ctx.session.commit()
    nome = estado.nome.split()[0] if estado.nome else "tudo bem"
    resposta = await whatsapp_client.enviar_template(
        ctx.conversa.numero_whatsapp, MODELO_PAGAMENTO_RECEBIDO, [nome], botoes=["Vamos lá"]
    )
    await conversation.registrar_mensagem_enviada(
        ctx.session,
        ctx.conversa,
        _com_nome(textos()["pagamento.recebido"].bolhas[0], estado.nome),
        tipo="template",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
    )
    return []


async def _pagou_e_nao_terminou(
    ctx: Contexto, ate: datetime | None, agora: datetime
) -> Falas | None:
    """Sem resposta 24 h depois do lembrete dos dados ou do horário (ou do `pagamento_recebido`),
    pendência da coordenadora. A janela já fechou: nada vai para a pessoa."""
    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    marcos = [
        m
        for m in (estado.lembrete_etapa_em, _quando(campos, "_pagamento_recebido_em"))
        if m
    ]
    if (
        estado.etapa not in ("dados", "horario")
        or campos.get("pagamento") != "confirmado"
        or campos.get("_pendencia_pagou_em")
        or not marcos
        or _sem_lembrete(estado)
    ):
        return None
    marco = max(_com_fuso(m) for m in marcos)
    if agora < marco + timedelta(
        hours=config_negocio.valor("prazo_pagou_parou_horas")
    ) or (ate and ate - JANELA_WHATSAPP > marco):
        return None
    est.registrar_campos(estado, _pendencia_pagou_em=agora.isoformat())
    efeito = Efeito(
        chamar_coordenadora=("pagou_e_nao_terminou", f"pagou e parou na etapa {estado.etapa}")
    )
    await turno.aplicar_efeito(ctx, efeito, "pagou_e_nao_terminou")
    return []


async def _retomar_decisao(ctx: Contexto, ate: datetime | None, agora: datetime) -> Falas | None:
    """Duas no total: 40 min e 23 h depois da última mensagem dela; a que ficou para trás
    (app fora do ar) não sai antes da seguinte."""
    estado = ctx.estado
    feitas = estado.campos_fluxo.get("_retomadas_decisao", 0)
    if (
        (estado.fluxo, estado.etapa) != ("terapia", "decisao")
        or feitas >= 2
        or _sem_lembrete(estado)
        or not inicio_contato.janela_aberta(ate, agora)
    ):
        return None
    ultima = ate - JANELA_WHATSAPP
    if agora >= momento_do_lembrete(ultima):
        est.registrar_campos(estado, _retomadas_decisao=2)
        return [_fala(_versao_da_frase(estado, "decisao.retomada_2"), estado)]
    if feitas == 0 and agora >= ultima + RETOMADA_1:
        est.registrar_campos(estado, _retomadas_decisao=1)
        return [_fala("decisao.retomada_1", estado)]
    return None


async def _lembrar_etapa(ctx: Contexto, ate: datetime | None, agora: datetime) -> Falas | None:
    """Um só por etapa (`mudar_etapa` zera `lembrete_etapa_em`), dentro da janela de 24 h."""
    estado = ctx.estado
    if (
        estado.lembrete_etapa_em
        or estado.etapa == "decisao"
        or _sem_lembrete(estado)
        or not inicio_contato.janela_aberta(ate, agora)
        or agora < _momento_do_lembrete_da_etapa(estado, ate - JANELA_WHATSAPP)
    ):
        return None
    falas = _falas_do_lembrete(estado)
    if falas:
        estado.lembrete_etapa_em = agora
    return falas


_PASSOS = (
    _responder_faixa,
    _reconferir_mensalidade,
    _conferir_pagamento,
    _pagou_e_nao_terminou,
    _retomar_decisao,
    confirmacao.confirmar_primeira_sessao,
    acompanhamento.contato_pos_sessao,
    acompanhamento.contato_sessenta,
    modo_equipe.avisar_paciente_novo,
    modo_equipe.enviar_alertas_adiados,
    _lembrar_etapa,
)


async def _cuidar(conversa_id: int, hamilton, agora: datetime) -> None:
    """O primeiro passo que tem o que fazer: grava, faz commit e só então envia."""
    from app.routers import webhook  # o webhook importa o turno: no topo, import circular

    async with async_session() as db:
        conversa = await db.get(Conversa, conversa_id)
        estado = (
            await db.execute(
                select(EstadoConversa).where(EstadoConversa.conversa_id == conversa_id)
            )
        ).scalar_one()
        if estado.na_coordenadora_desde or conversa.modo == "humano":
            return
        ate = await inicio_contato.janela_ate(db, conversa)
        ctx = Contexto(session=db, conversa=conversa, estado=estado, hamilton=hamilton)
        for passo in _PASSOS:
            falas = await passo(ctx, ate, agora)
            if falas is None:
                continue
            await db.commit()
            await webhook.enviar_falas_sofia2(db, conversa, conversa.numero_whatsapp, falas)
            return


async def rodar_relogio(hamilton, agora: datetime | None = None) -> None:
    """Uma volta, só nas conversas da Sofia-2 cujo número está em `numeros_sofia2`. Conversa
    com turno em andamento (lock do webhook ocupado) fica para a volta seguinte; falha numa
    conversa não para as outras e vai ao log só com o id dela."""
    agora = agora or relogio.agora()
    async with async_session() as db:
        conversas = (
            await db.execute(
                select(Conversa.id, Conversa.numero_whatsapp)
                .join(EstadoConversa, EstadoConversa.conversa_id == Conversa.id)
                .where(
                    EstadoConversa.na_coordenadora_desde.is_(None),
                    Conversa.modo != "humano",
                )
            )
        ).all()
    for conversa_id, numero in conversas:
        if not contato.na_lista(numero, "numeros_sofia2"):
            continue
        lock = serializacao.lock_da_conversa(numero)
        if lock.locked():
            continue
        try:
            async with lock:
                await _cuidar(conversa_id, hamilton, agora)
        except Exception as exc:  # noqa: BLE001 — uma conversa não para o relógio
            logger.error(
                "Relógio da Sofia-2: conversa %s falhou (%s)", conversa_id, type(exc).__name__
            )
