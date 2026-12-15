"""Etapa 8 da terapia: faixas de R$ 200, R$ 150 e até R$ 100.

Campos em `estado.campos_fluxo`:
    faixa: 200, 150 ou 100 (a escolha)
    fila: {"faixa": 200, "desde": iso} enquanto espera vaga
    reserva: {"faixa": 200, "ate": iso}, do "Tem vaga, sim!" ou da vaga aberta
    _verificar_faixa_em: iso da resposta à conferência (5 min depois do toque)
    indicacoes_fora: nomes curtos dos lugares indicados (pergunta dos 60 dias)

O agendador não tem espera de minutos: quem roda a fila de envios chama
`responder_verificacao` para as conversas com `_verificar_faixa_em` vencido.
"""

from datetime import datetime, time, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services import config_negocio
from app.sofia2 import escolha, relogio
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, schema
from app.sofia2.estado import registrar_campos
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

ESPERA_VERIFICACAO = timedelta(minutes=5)
HORA_FIM_RESERVA = time(21)
FAIXA_DO_BOTAO = {"R$ 200 por mês": 200, "R$ 150 por mês": 150}
BOTAO_ATE_100 = "Até R$ 100 por mês"
FICO_NA_FILA, SEM_FILA, FORA = (
    "Fico na fila",
    "R$ 250, sem fila",
    "Opções fora da Allos",
)
QUERO_COMECAR, AGORA_NAO, NAO_PRECISO = (
    "Quero começar",
    "Agora não dá",
    "Não preciso mais",
)
DESTINO_PAGAMENTO = "pagamento"
FRASE_DA_FILA = ", mas ela costuma andar bem rápido"
# (nome curto, idade mínima, item da bolha 2). Só os dois nacionais: sem indicação
# regional por DDD (decisão de 15/12).
LUGARES_NACIONAIS = (
    (
        "APOIAR",
        14,
        "*APOIAR* · Instituto de Psicologia da USP\n"
        "Online, pra todo o Brasil, a partir dos 14 anos. "
        "A inscrição é por e-mail: apoiar@usp.br",
    ),
    (
        "Clínica Social da ABPBE",
        18,
        "*Clínica Social da ABPBE* · Associação Brasileira de Psicologia Baseada em Evidências\n"
        "Online, pra quem tem 18 anos ou mais e está no CadÚnico. "
        "A inscrição é pelo site: abpbe.org/clinica-social",
    ),
)
_ABERTURA_TRES = "Separei três lugares que provavelmente cabem no seu bolso."
_ABERTURA_DOIS = "Separei dois lugares gratuitos."


def _botoes(*titulos: str) -> Botoes:
    return [(t, t) for t in titulos]


def _fala(nome: str, valores: dict | None = None, botoes: Botoes | None = None):
    return [(b, botoes) for b in textos()[nome].renderizar(valores)]


def _fim_da_reserva(agora: datetime) -> datetime:
    return datetime.combine(
        agora.date() + timedelta(days=1), HORA_FIM_RESERVA, tzinfo=relogio.FUSO
    )


def _reserva_aberta(reserva: dict | None, agora: datetime) -> bool:
    return bool(reserva) and datetime.fromisoformat(reserva["ate"]) > agora


async def contar_fila_e_reservas(
    db: AsyncSession, faixa: int, agora: datetime, exceto_conversa: int | None = None
) -> tuple[int, int]:
    """(tamanho da fila, reservas abertas) da faixa, lendo o estado de todas as conversas."""
    campos = EstadoConversa.campos_fluxo
    consulta = select(campos).where(
        or_(
            campos["fila"]["faixa"].as_integer() == faixa,
            campos["reserva"]["faixa"].as_integer() == faixa,
        )
    )
    if exceto_conversa:
        consulta = consulta.where(EstadoConversa.conversa_id != exceto_conversa)
    linhas = (await db.execute(consulta)).scalars()
    fila = reservas = 0
    for c in linhas:
        fila += (c.get("fila") or {}).get("faixa") == faixa
        reserva = c.get("reserva") or {}
        reservas += reserva.get("faixa") == faixa and _reserva_aberta(reserva, agora)
    return fila, reservas


def faixas_com_vaga_aberta(
    perfis: list[dict],
    horarios: list[dict],
    filas: dict[int, int],
    reservas_abertas: dict[int, int],
) -> list[int]:
    """Faixas cuja fila inteira recebe o `vaga_aberta` agora (o envio respeita 9h-21h)."""
    return [
        faixa
        for faixa, fila in filas.items()
        if escolha.vaga_aberta(
            faixa, perfis, horarios, fila, reservas_abertas.get(faixa, 0)
        )
    ]


def oferecer_vaga_aberta(
    estado: EstadoConversa, agora: datetime | None = None
) -> Efeito:
    """Para cada pessoa da fila: sai da fila e fica com a reserva até as 21h de amanhã."""
    agora = agora or relogio.agora()
    faixa = estado.campos_fluxo["fila"]["faixa"]
    registrar_campos(
        estado,
        faixa=faixa,
        fila=None,
        reserva={"faixa": faixa, "ate": _fim_da_reserva(agora).isoformat()},
    )
    return Efeito(
        falas=_fala(
            "faixas.vaga_aberta",
            {"nome": estado.nome, "faixa": faixa},
            _botoes(QUERO_COMECAR, AGORA_NAO, NAO_PRECISO),
        )
    )


def _iniciar_verificacao(estado: EstadoConversa, faixa: int, agora: datetime) -> Efeito:
    registrar_campos(
        estado,
        faixa=faixa,
        _verificar_faixa_em=(agora + ESPERA_VERIFICACAO).isoformat(),
    )
    return Efeito(falas=_fala("faixas.verificando"))


async def conferir_vaga(
    ctx: Contexto, fila: int, reservas_abertas: int, agora: datetime | None = None
) -> Efeito:
    """A resposta da conferência: com vaga, reserva e pagamento; sem, entra na fila."""
    agora = agora or relogio.agora()
    estado = ctx.estado
    faixa = estado.campos_fluxo["faixa"]
    perfis = await ctx.hamilton.perfis_terapeutas()
    horarios = await ctx.hamilton.horarios_livres()
    registrar_campos(estado, _verificar_faixa_em=None)
    if escolha.faixa_tem_vaga(faixa, perfis, horarios, fila, reservas_abertas):
        registrar_campos(
            estado,
            fila=None,
            clinica=escolha.CLINICA_ESCOLA,
            reserva={"faixa": faixa, "ate": _fim_da_reserva(agora).isoformat()},
        )
        return Efeito(
            falas=_fala("faixas.tem_vaga", {"faixa": faixa}),
            nova_etapa=DESTINO_PAGAMENTO,
        )
    atual = estado.campos_fluxo.get("fila")
    if not atual or atual["faixa"] != faixa:
        registrar_campos(estado, fila={"faixa": faixa, "desde": agora.isoformat()})
    falas = _fala("faixas.sem_vaga", botoes=_botoes(FICO_NA_FILA, SEM_FILA, FORA))
    if not config_negocio.valor("frase_fila_ativa"):
        falas = [(texto.replace(FRASE_DA_FILA, ""), botoes) for texto, botoes in falas]
    return Efeito(falas=falas)


async def responder_verificacao(ctx: Contexto, agora: datetime | None = None) -> Efeito:
    agora = agora or relogio.agora()
    fila, reservas = await contar_fila_e_reservas(
        ctx.session, ctx.estado.campos_fluxo["faixa"], agora, ctx.estado.conversa_id
    )
    return await conferir_vaga(ctx, fila, reservas, agora)


def indicacoes_ate_100(estado: EstadoConversa) -> Efeito:
    """Bolhas 1 a 3 da faixa de até R$ 100, só com os lugares que atendem a idade."""
    lugares = [
        (nome, item)
        for nome, minima, item in LUGARES_NACIONAIS
        if estado.idade is None or estado.idade >= minima
    ]
    if not lugares:
        return Efeito(
            nota_ao_modelo=(
                "Nenhum lugar da lista de até R$ 100 atende a idade de quem vai ser atendido. "
                "Diga isso em uma frase, com as suas palavras; a coordenadora foi chamada."
            ),
            chamar_coordenadora=(
                "outro",
                "sem indicação até R$ 100 para a idade do paciente",
            ),
        )
    itens = ("\n\n".join(item for _, item in lugares), None)
    # Com um lugar só (14 a 17 anos) a bolha 1, que fala de vários lugares, não tem versão aprovada.
    falas = [itens]
    if len(lugares) > 1:
        (bolha_1,) = textos()["faixas.ate_100_bolha_1"].renderizar()
        falas.insert(0, (bolha_1.replace(_ABERTURA_TRES, _ABERTURA_DOIS), None))
    if estado.campos_fluxo.get("aviso_60_dias"):
        falas += _fala("faixas.ate_100_bolha_3")
    ja = estado.campos_fluxo.get("indicacoes_fora") or []
    registrar_campos(
        estado, indicacoes_fora=[*ja, *(n for n, _ in lugares if n not in ja)]
    )
    return Efeito(falas=falas)


def _sair_da_fila(estado: EstadoConversa, texto: str) -> Efeito:
    registrar_campos(estado, fila=None, reserva=None)
    return Efeito(falas=_fala(texto))


async def como_botao(ctx: Contexto, argumentos: dict) -> Efeito:
    estado, botao, agora = ctx.estado, argumentos["botao"], relogio.agora()
    if botao in FAIXA_DO_BOTAO:
        return _iniciar_verificacao(estado, FAIXA_DO_BOTAO[botao], agora)
    if botao == BOTAO_ATE_100:
        registrar_campos(estado, faixa=100)
        return indicacoes_ate_100(estado)
    if botao == FORA:
        return indicacoes_ate_100(estado)
    if botao == FICO_NA_FILA:
        return Efeito(falas=_fala("faixas.fico_na_fila"))
    if botao == SEM_FILA:
        registrar_campos(estado, fila=None, faixa=None, clinica=escolha.CLINICA_ESCOLA)
        return Efeito(nova_etapa=DESTINO_PAGAMENTO)
    if botao == QUERO_COMECAR:
        if _reserva_aberta(estado.campos_fluxo.get("reserva"), agora):
            return Efeito(nova_etapa=DESTINO_PAGAMENTO)
        return _iniciar_verificacao(estado, estado.campos_fluxo["faixa"], agora)
    if botao == AGORA_NAO:
        return _sair_da_fila(estado, "faixas.vaga_aberta_agora_nao")
    return _sair_da_fila(estado, "faixas.vaga_aberta_nao_preciso")


BOTOES = [
    *FAIXA_DO_BOTAO,
    BOTAO_ATE_100,
    FICO_NA_FILA,
    SEM_FILA,
    FORA,
    QUERO_COMECAR,
    AGORA_NAO,
    NAO_PRECISO,
]

FERRAMENTAS = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque no botão faria, quando a pessoa escolhe por escrito.",
            {"botao": {"type": "string", "enum": BOTOES}},
            ["botao"],
        ),
        como_botao,
    )
}
