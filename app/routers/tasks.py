"""Endpoint de tarefas agendadas, disparadas por um cron externo.

Protegido por token (settings.tasks_token), via header X-Tasks-Token ou query
?token=. São três rodadas independentes: follow-up de lead parado (Frente 2),
pesquisas de satisfação (Demanda C) e cobrança da mensalidade (Demanda D).
"""

import hmac
import logging
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import get_db
from app.services import (
    anotacao,
    cadastro_abandonado,
    cobranca,
    encaminhamento,
    config_negocio,
    contato,
    lembretes_terapeutas,
    llm_client,
    pagamentos,
    pesquisa,
    programadas,
    seguimento,
    stripe_client,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tasks", tags=["tasks"])

# Contados do começo do pedido de `/tasks/lembretes-terapeutas`. Depois do
# primeiro, a cobrança não aborda mais ninguém nesta rodada; depois do segundo,
# não começa cobrança que chame o modelo (o convite, rápido, ainda sai). A
# anotação vem depois, com o próprio teto de 10s.
PRAZO_PESQUISAS_SEGUNDOS = 9
PRAZO_PESQUISA_COM_IA_SEGUNDOS = 4
PRAZO_COBRANCAS_SEGUNDOS = 12
PRAZO_COBRANCA_COM_IA_SEGUNDOS = 6


def _token_valido(request: Request) -> bool:
    """Token configurado e batendo (header ou query). Vazio = sempre nega."""
    if not settings.tasks_token:
        return False
    enviado = request.headers.get("X-Tasks-Token") or request.query_params.get("token") or ""
    return hmac.compare_digest(enviado, settings.tasks_token)


@router.post("/seguimentos")
async def disparar_seguimentos(request: Request, db: AsyncSession = Depends(get_db)):
    """Dispara os follow-ups de leads parados (chamado pelo cron externo)."""
    if not _token_valido(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    enviados = await seguimento.rodar_seguimentos(db)
    # Pendurado aqui de propósito, em vez de um cron novo: cron que alguém
    # precisa lembrar de criar no painel externo é feature que nunca roda. As
    # duas rodadas tratam do mesmo caso (lead que parou de responder), só que em
    # janelas diferentes — o follow-up tenta trazer de volta em 20h, e este
    # deixa pronta, depois de 24h de silêncio, a ficha do que ela já tinha
    # contado. **Não cadastra**: quem confirma é gente, na tela Hoje.
    resgates = await cadastro_abandonado.rodar_resgates(db)
    return {"enviados": enviados, "resgates_de_cadastro": resgates}


@router.post("/pesquisas")
async def disparar_pesquisas(request: Request, db: AsyncSession = Depends(get_db)):
    """Dispara as pesquisas de satisfação (chamado pelo cron externo).

    Uma rodada: aborda quem tem avaliação pendente no Hamilton, manda o lembrete
    de quem está em silêncio e encerra quem passou do prazo. A fila é do
    Hamilton — se ele estiver fora do ar, a rodada não faz nada e tenta de novo
    na próxima (nada se perde).
    """
    if not _token_valido(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return await pesquisa.rodar_pesquisas(db)


@router.post("/cobrancas")
async def disparar_cobrancas(request: Request, db: AsyncSession = Depends(get_db)):
    """Dispara as cobranças da mensalidade (chamado pelo cron externo).

    Uma rodada: aborda quem já teve a primeira consulta **realizada** e ainda não
    foi cobrado, manda o lembrete único de quem está em silêncio e encerra quem
    passou do prazo. Desligada em `/painel/config` (`cobranca_ativa`), a rodada
    não aborda ninguém — o endpoint continua respondendo 200.

    Pode rodar no mesmo cron das pesquisas; quem está em pesquisa é pulado aqui e
    cobrado por `pesquisa.finalizar` quando ela terminar.

    Desde 30/11/2026 a mesma rodada vai no `/tasks/lembretes-terapeutas`, que é
    o cron que existe de verdade. Não agende este também: duas rodadas ao mesmo
    tempo poderiam abordar a mesma pessoa duas vezes. Fica para rodar à mão.
    """
    if not _token_valido(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return await cobranca.rodar_cobrancas(db)


@router.post("/stripe")
async def disparar_stripe(request: Request, simular: bool = False):
    """Põe o fim da linha nas assinaturas de parcelado (chamado pelo cron externo).

    Endpoint SEPARADO do `/tasks/cobrancas` de propósito: aquele só faz algo com
    `cobranca_ativa` ligada, que hoje está desligada — pendurar isto lá
    significaria que o conserto do parcelado não roda até alguém ligar a cobrança
    automática, que é uma decisão sem relação nenhuma com esta.

    `?simular=1` devolve exatamente o que faria, sem escrever no Stripe.
    """
    if not _token_valido(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if not stripe_client.configurado():
        return {"desligado": "stripe"}
    if not simular and not config_negocio.valor("limitar_parcelado_ativo"):
        return {"desligado": "limitar_parcelado_ativo"}
    try:
        return await pagamentos.limitar_parcelado(simular=simular)
    except stripe_client.StripeError:
        logger.error("Rodada de limite do parcelado falhou ao falar com o Stripe")
        return JSONResponse({"error": "stripe_indisponivel"}, status_code=503)


@router.post("/lembretes-terapeutas")
async def disparar_lembretes_terapeutas(request: Request, db: AsyncSession = Depends(get_db)):
    """Agenda do dia e pendências da semana dos terapeutas (cron a cada 30 min).

    A rodada do encaminhamento assistido vai pendurada aqui, e não num cron
    novo, porque este é o que comprovadamente existe no painel externo: solta
    as reservas sem resposta no prazo e registra os pedidos novos. Ela tem a
    própria trava no Hamilton (``ENCAMINHAMENTO_ATIVO``).

    A rodada é barata quando não há ninguém na vez: o Hamilton devolve a fila
    vazia. Quem decide quem recebe, e quando, é ele (ver
    services/lembretes_terapeutas.py) — inclusive a trava geral, desligada por
    padrão.
    """
    if not _token_valido(request):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    inicio = time.monotonic()
    resultado = await lembretes_terapeutas.rodar(db)
    resultado["encaminhamento"] = await encaminhamento.rodar(db)
    # Mesma razão do encaminhamento para vir pendurada aqui. Confere aos poucos
    # quais conversas antigas são de terapeuta (ver services/contato.py).
    resultado["contatos"] = await contato.conferir(db)
    # Mensagens que a equipe (ou a Sofia) programou para uma data. Aqui pelo
    # mesmo motivo: é o cron de 30 em 30 minutos que existe de verdade.
    resultado["programadas"] = await programadas.rodar(db)
    # Pesquisas (01/12/2026), pelo mesmo motivo, e ANTES da cobrança: a pesquisa
    # da 1ª sessão vem primeiro e encadeia a cobrança quando termina. Sem a rede
    # da linha de base (`abrir_entradas=False`, ver o topo de services/pesquisa.py).
    try:
        resultado["pesquisas"] = await pesquisa.rodar_pesquisas(
            db,
            prazo=inicio + PRAZO_PESQUISAS_SEGUNDOS,
            prazo_ia=inicio + PRAZO_PESQUISA_COM_IA_SEGUNDOS,
            abrir_entradas=False,
        )
    except Exception:  # noqa: BLE001 — os lembretes dos terapeutas vêm antes
        logger.exception("Rodada de pesquisas falhou; o resto do cron segue")
        await db.rollback()
        resultado["pesquisas"] = {"erro": "falhou"}
    # Cobrança da mensalidade, pelo mesmo motivo (30/11/2026): o
    # `/tasks/cobrancas` nunca foi agendado no painel externo e a cobrança nunca
    # rodou. Com prazo, porque este pedido carrega os lembretes dos terapeutas e
    # o cron corta em 30s; e sem derrubar o resto se falhar.
    try:
        resultado["cobrancas"] = await cobranca.rodar_cobrancas(
            db,
            prazo=inicio + PRAZO_COBRANCAS_SEGUNDOS,
            prazo_ia=inicio + PRAZO_COBRANCA_COM_IA_SEGUNDOS,
        )
    except Exception:  # noqa: BLE001 — os lembretes dos terapeutas vêm antes
        logger.exception("Rodada de cobrança falhou; o resto do cron segue")
        await db.rollback()
        resultado["cobrancas"] = {"erro": "falhou"}
    # O que a pessoa já contou vai para o card "Dados coletados" quando a
    # conversa esfria, sem esperar o cadastro (ver services/anotacao.py).
    resultado["anotacoes"] = await anotacao.rodar(db)
    # A IA está de pé? Sem crédito, o alerta "SOFIA SEM IA" sai daqui em até
    # meia hora, sem esperar um paciente escrever e cair na falha. Só em
    # produção: fora dela é uma chamada paga à OpenAI a cada teste do cron.
    if settings.environment.strip().lower() == "production":
        resultado["ia"] = await llm_client.verificar_ia()
    return resultado
