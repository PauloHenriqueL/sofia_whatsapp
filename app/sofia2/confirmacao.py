"""Confirmação da primeira sessão (terapia; `acompanhamento.md`, Depois da primeira sessão).

A pergunta vai a até três pessoas, uma de cada vez: o terapeuta 2 h depois do horário, o
supervisor se o terapeuta não respondeu em 24 h, a coordenação se o supervisor não
respondeu em 3 dias. Nível sem destinatário (sem supervisor, sem WhatsApp) é pulado na
hora; terapeuta fora da lista de contatos vai direto à coordenação. Antes de cada envio,
o Hamilton é consultado: sessão já registrada lá vale como "Aconteceu". Remarcada recomeça
2 h depois do novo horário, pelo terapeuta. Não resolvida chama a coordenadora uma vez,
pelo sistema, a não ser que tenha sido ela a responder.

A pendência é uma só no Hamilton (`confirmacao:<paciente_id>:<sessão>`, aberta e fechada
pelo cliente de `modo_equipe`); cada destinatário recebe no próprio `estado.pendencias` o
item no formato único das pendências da equipe. Na conversa do paciente ficam `marcacao`
(do horário), `_sessao_em` (a data que vale, quando mudou), `_confirmacoes` (a quem já
saiu ou foi pulado), `_pendencia_id` e o registro (`sessao_confirmada`, `confirmada_por`,
`motivo_nao_aconteceu`, `nova_data`).

`modo_equipe` importa este módulo no topo; aqui ele é importado dentro das funções.
"""

from datetime import date, datetime, time, timedelta

from sqlalchemy import String, cast, select

from app.services import config_negocio, escalation
from app.services.hamilton_client import HamiltonError, para_wa_id
from app.sofia2 import acompanhamento, coordenadora, relogio
from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.horario import DIAS_EXTENSO
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

MODELO = "confirmacao_primeira_sessao"
PENDENCIA = "confirmacao_primeira_sessao"
TERAPEUTA, SUPERVISOR, COORDENACAO, HAMILTON = (
    "terapeuta",
    "supervisor",
    "coordenacao",
    "hamilton",
)
ORDEM = (TERAPEUTA, SUPERVISOR, COORDENACAO)
DEPOIS_DA_SESSAO = timedelta(hours=2)
PRAZO_COORDENACAO = timedelta(days=3)


def prazo(quem: str) -> timedelta:
    """O do terapeuta e o do supervisor vêm do painel; o da coordenação é fixo."""
    if quem == TERAPEUTA:
        return timedelta(hours=config_negocio.valor("prazo_confirmacao_terapeuta_horas"))
    if quem == SUPERVISOR:
        return timedelta(days=config_negocio.valor("prazo_confirmacao_supervisor_dias"))
    return PRAZO_COORDENACAO
ACONTECEU, NAO_ACONTECEU, REMARCADA = "Aconteceu", "Não aconteceu", "Foi remarcada"
_RESOLVIDA = ("aconteceu", "nao_aconteceu")


def sessao_em(campos: dict) -> datetime | None:
    """O horário da sessão a confirmar: o da reserva, ou o novo, se mudou."""
    if novo := campos.get("_sessao_em"):
        return datetime.fromisoformat(novo)
    if not (marcacao := campos.get("marcacao")):
        return None
    return datetime.combine(
        date.fromisoformat(marcacao["dat_primeira_sessao"]),
        time.fromisoformat(marcacao["hora_inicio"]),
        tzinfo=relogio.FUSO,
    )


def mudar_sessao(estado: EstadoConversa, quando: datetime) -> None:
    """Data nova da primeira sessão (remarcada, ou combinada com o terapeuta): a
    confirmação recomeça do terapeuta, 2 h depois dela, com pendência nova."""
    est.registrar_campos(
        estado, _sessao_em=quando.isoformat(), _confirmacoes=[], _pendencia_id=None
    )


def data_e_hora(quando: datetime) -> str:
    """ "quarta, dia 16, às 15h", como no exemplo do modelo da Meta."""
    quando = quando.astimezone(relogio.FUSO)
    dia = DIAS_EXTENSO[quando.weekday()].removesuffix("-feira")
    minutos = f"{quando.minute:02d}" if quando.minute else ""
    return f"{dia}, dia {quando.day}, às {quando.hour}h{minutos}"


def proximo_envio(campos: dict) -> datetime | None:
    """Quando vence a próxima pergunta; None depois da coordenação."""
    enviadas = campos.get("_confirmacoes") or []
    if len(enviadas) == len(ORDEM):
        return None
    if not enviadas:
        return sessao_em(campos) + DEPOIS_DA_SESSAO
    ultima = enviadas[-1]
    return datetime.fromisoformat(ultima["em"]) + prazo(ultima["quem"])


async def contatos_do_terapeuta(hamilton, terapeuta_id: int) -> dict:
    """`terapeuta` e `supervisor` ({nome, whatsapp}) e a `coordenacao` (lista). Terapeuta
    fora da lista: só a coordenação."""
    todos = await hamilton._ler_sofia2("terapeutas/contatos/")
    linha = next((c for c in todos if c["terapeuta_id"] == terapeuta_id), None)
    return linha or {"coordenacao": todos[0]["coordenacao"] if todos else []}


async def _sessao_registrada(hamilton, campos: dict) -> bool:
    paciente_id = campos.get("paciente_hamilton_id")
    if not paciente_id:
        return False
    vinculo = await hamilton._ler_sofia2(f"pacientes/{paciente_id}/vinculo/")
    return bool(vinculo.get("primeira_sessao_realizada"))


def _destinatario(contatos: dict, quem: str) -> tuple[dict, str] | None:
    """(contato, número de envio) de quem, ou None se não há a quem perguntar."""
    contato = (
        next(iter(contatos.get("coordenacao") or []), None)
        if quem == COORDENACAO
        else contatos.get(quem)
    )
    numero = para_wa_id((contato or {}).get("whatsapp"))
    return (contato, numero) if numero else None


async def fechar_pendencias(session, pendencia_id: int) -> None:
    """Tira o item da pendência `pendencia_id` do `estado.pendencias` de todas as conversas."""
    estados = (
        await session.execute(
            select(EstadoConversa).where(
                cast(EstadoConversa.pendencias, String) != "[]"
            )
        )
    ).scalars()
    for estado in estados:
        if any(p.get("id") == pendencia_id for p in estado.pendencias):
            estado.pendencias = [
                p for p in estado.pendencias if p.get("id") != pendencia_id
            ]


def _aconteceu(estado: EstadoConversa, quem: str) -> None:
    est.registrar_campos(
        estado,
        sessao_confirmada="aconteceu",
        confirmada_por=quem,
        _sessao_aconteceu_em=sessao_em(estado.campos_fluxo).date().isoformat(),
    )
    acompanhamento.abrir_contato_pos_sessao(estado)


async def _abrir_no_hamilton(ctx: Contexto, quem: str, agora: datetime) -> int:
    from app.sofia2 import modo_equipe

    campos = ctx.estado.campos_fluxo
    paciente_id = campos.get("paciente_hamilton_id")
    resposta = await modo_equipe.abrir_pendencia(
        ctx.hamilton,
        {
            "chave": f"confirmacao:{paciente_id}:{sessao_em(campos).isoformat()}",
            "tipo": PENDENCIA,
            "descricao": f"Confirmar a primeira sessão de {data_e_hora(sessao_em(campos))}",
            "quem": quem,
            "dat_prazo": (agora + prazo(quem)).isoformat(),
            "terapeuta": campos["marcacao"]["terapeuta_id"],
            "paciente": paciente_id,
        },
    )
    return resposta["pendencia_id"]


async def _perguntar(ctx: Contexto, contatos: dict, agora: datetime) -> None:
    """Pula os níveis sem destinatário, grava pendência e envio, faz commit e só então envia."""
    from app.sofia2 import modo_equipe

    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    enviadas = list(campos.get("_confirmacoes") or [])
    paciente = acompanhamento.primeiro_nome(campos.get("nome_completo") or estado.nome)
    achado = None
    for quem in ORDEM[len(enviadas) :]:
        achado = _destinatario(contatos, quem)
        # Fora do teste, o nível é pulado antes de abrir a pendência.
        if achado and not await modo_equipe.fora_do_teste(ctx.session, achado[1], paciente):
            break
        achado = None
        enviadas.append({"quem": quem, "em": agora.isoformat(), "conversa_id": None})
    if achado is None:
        est.registrar_campos(estado, _confirmacoes=enviadas)
        await ctx.session.commit()
        return
    contato, numero = achado
    pendencia_id = campos.get("_pendencia_id") or await _abrir_no_hamilton(
        ctx, quem, agora
    )
    conversa = await modo_equipe.entregar_pendencia(
        ctx.session,
        numero,
        {
            "id": pendencia_id,
            "tipo": PENDENCIA,
            "quem": quem,
            "paciente": paciente,
            "paciente_id": campos.get("paciente_hamilton_id"),
            "conversa_id": estado.conversa_id,
            "sessao": sessao_em(campos).isoformat(),
        },
    )
    enviadas.append({"quem": quem, "em": agora.isoformat(), "conversa_id": conversa.id})
    est.registrar_campos(estado, _confirmacoes=enviadas, _pendencia_id=pendencia_id)
    await ctx.session.commit()
    valores = {
        "nome": acompanhamento.primeiro_nome(contato["nome"]),
        "paciente": paciente,
        "terapeuta": "você"
        if quem == TERAPEUTA
        else acompanhamento.primeiro_nome(
            (contatos.get("terapeuta") or {}).get("nome")
        ),
        "data e hora": data_e_hora(sessao_em(campos)),
    }
    await modo_equipe.enviar_a_equipe(
        ctx.session, conversa, "pos_sessao.confirmacao", MODELO, valores, pendencia_id, agora
    )


async def _alertar_nao_resolvida(ctx: Contexto) -> None:
    estado = ctx.estado
    saida = await coordenadora.chamar_coordenadora(
        ctx.session,
        estado,
        "primeira_sessao_nao_resolvida",
        data_e_hora(sessao_em(estado.campos_fluxo)),
    )
    est.registrar_campos(estado, _alertar_nao_resolvida=False)
    await ctx.session.commit()
    await escalation.alertar_equipe(ctx.session, saida.quem, saida.motivo)


async def confirmar_primeira_sessao(
    ctx: Contexto, ate: datetime | None, agora: datetime
) -> list | None:
    """Passo do relógio: o chamado da não resolvida ou a pergunta do nível que venceu,
    só das 9h às 21h. Nada vai para o paciente (devolve [] quando agiu)."""
    from app.sofia2 import modo_equipe

    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    if not relogio.pode_enviar(quando=agora):
        return None
    if campos.get("_alertar_nao_resolvida"):
        await _alertar_nao_resolvida(ctx)
        return []
    if (
        not campos.get("marcacao")
        or campos.get("sessao_confirmada") in _RESOLVIDA
        or campos.get("_troca_depois_da_primeira_sessao")
    ):
        return None
    vence = proximo_envio(campos)
    if vence is None or agora < vence:
        return None
    try:
        if await _sessao_registrada(ctx.hamilton, campos):
            if pendencia_id := campos.get("_pendencia_id"):
                await modo_equipe.fechar_pendencia(
                    ctx.hamilton, pendencia_id, "Sessão registrada no Hamilton."
                )
                await fechar_pendencias(ctx.session, pendencia_id)
            _aconteceu(estado, HAMILTON)
            return []
        contatos = await contatos_do_terapeuta(ctx.hamilton, campos["marcacao"]["terapeuta_id"])
        await _perguntar(ctx, contatos, agora)
    except HamiltonError:
        return None
    return []


async def _resolver(
    ctx: Contexto,
    pendencia: dict,
    resultado: str,
    quando: datetime | None = None,
    resumo: str | None = None,
) -> Efeito:
    """Fecha a pendência no Hamilton e no estado de todos e grava o resultado na conversa do
    paciente. Se alguém já tinha fechado, o que a resposta dispara já foi disparado."""
    from app.sofia2 import modo_equipe

    if resultado == "aconteceu":
        resolucao = "A primeira sessão aconteceu."
    elif resultado == "remarcada":
        resolucao = f"Remarcada para {data_e_hora(quando)}."
    else:
        resolucao = f"Não resolvida: {resumo or 'sem resumo'}"
    ja_estava = await modo_equipe.fechar_pendencia(
        ctx.hamilton, pendencia["id"], resolucao
    )
    await fechar_pendencias(ctx.session, pendencia["id"])
    if ja_estava:
        return Efeito(
            nota_ao_modelo="Essa confirmação já tinha sido respondida: agradeça em uma frase."
        )
    paciente = await est.obter_ou_criar(ctx.session, pendencia["conversa_id"])
    quem = pendencia["quem"]
    if resultado == "aconteceu":
        _aconteceu(paciente, quem)
        return Efeito(
            falas=[(b, None) for b in textos()["pos_sessao.aconteceu"].bolhas]
        )
    if resultado == "remarcada":
        mudar_sessao(paciente, quando)
        est.registrar_campos(
            paciente,
            sessao_confirmada="remarcada",
            confirmada_por=quem,
            nova_data=quando.isoformat(),
        )
        return Efeito(
            falas=[(b, None) for b in textos()["pos_sessao.remarcada_data"].bolhas]
        )
    chamar = quem != COORDENACAO and not paciente.campos_fluxo.get(
        "_chamado_nao_resolvida"
    )
    est.registrar_campos(
        paciente,
        sessao_confirmada="nao_aconteceu",
        confirmada_por=quem,
        motivo_nao_aconteceu=resumo,
        _alertar_nao_resolvida=chamar,
        _chamado_nao_resolvida=paciente.campos_fluxo.get("_chamado_nao_resolvida")
        or chamar,
    )
    return Efeito(
        nota_ao_modelo="Registrado como não resolvida. Feche em poucas palavras."
    )


_HAMILTON_FORA = Efeito(
    nota_ao_modelo="O Hamilton não respondeu e nada foi registrado: peça para a pessoa "
    "responder de novo daqui a pouco, em uma frase."
)


async def responder(ctx: Contexto, pendencia: dict, botao: str) -> Efeito:
    """O toque (ou a resposta escrita que vale como ele) num botão da confirmação, chamado
    pelo modo equipe com o item da pendência. [Não aconteceu] e [Foi remarcada] só
    perguntam: o resto vem escrito, e o modelo registra com `confirmar_sessao`."""
    if botao == NAO_ACONTECEU:
        return Efeito(
            falas=[(b, None) for b in textos()["pos_sessao.nao_aconteceu"].bolhas]
        )
    if botao == REMARCADA:
        return Efeito(
            falas=[(b, None) for b in textos()["pos_sessao.remarcada"].bolhas]
        )
    try:
        return await _resolver(ctx, pendencia, "aconteceu")
    except HamiltonError:
        return _HAMILTON_FORA


async def _confirmar_sessao(ctx: Contexto, argumentos: dict) -> Efeito:
    pendencia = next(
        (
            p
            for p in ctx.estado.pendencias
            if p.get("id") == argumentos.get("pendencia") and p.get("tipo") == PENDENCIA
        ),
        None,
    )
    if pendencia is None:
        return Efeito(
            nota_ao_modelo="Nada registrado: não há essa confirmação aberta para quem escreve. "
            "Se não estiver claro de que paciente a pessoa fala, pergunte."
        )
    resultado = argumentos.get("resultado")
    quando = None
    if resultado == "remarcada":
        try:
            quando = datetime.fromisoformat(
                str(argumentos.get("data_hora") or "").strip()
            )
        except ValueError:
            return Efeito(
                nota_ao_modelo="Nada registrado: falta a data nova. Pergunte a data, uma vez; "
                "se continuar sem data, registre como não resolvida."
            )
        quando = quando if quando.tzinfo else quando.replace(tzinfo=relogio.FUSO)
    try:
        if quando and pendencia.get("paciente_id"):
            resp = await ctx.hamilton._request(
                "POST",
                f"/api/v1/sofia2/pacientes/{pendencia['paciente_id']}/primeira-sessao/",
                json={"dat_primeira_sessao": quando.isoformat()},
            )
            if resp.status_code not in (200, 201):
                raise HamiltonError(
                    f"Data da primeira sessão não gravada ({resp.status_code})"
                )
        return await _resolver(
            ctx, pendencia, resultado, quando, argumentos.get("resumo")
        )
    except HamiltonError:
        return _HAMILTON_FORA


FERRAMENTAS_EQUIPE = {
    "confirmar_sessao": Ferramenta(
        schema(
            "confirmar_sessao",
            "A resposta à confirmação da primeira sessão: aconteceu, remarcada (com a data e "
            "a hora) ou não resolvida (com um resumo de uma linha); na não resolvida, o "
            "sistema chama a coordenadora.",
            {
                "pendencia": {"type": "integer", "description": "o id da pendência"},
                "resultado": {
                    "type": "string",
                    "enum": ["aconteceu", "remarcada", "nao_resolvida"],
                },
                "data_hora": {
                    "type": "string",
                    "description": "remarcada: AAAA-MM-DDTHH:MM",
                },
                "resumo": {
                    "type": "string",
                    "description": "não resolvida: o que houve, numa linha",
                },
            },
            ("pendencia", "resultado"),
        ),
        _confirmar_sessao,
    ),
}
