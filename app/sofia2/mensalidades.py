"""Mensalidades depois da venda e o registro da devolução (especificação da terapia, seções 6
e 13; relógios, "Depois da venda"; modelos-meta, Terapia).

Uma vez por dia, na primeira volta do relógio das 9h às 21h (`rodar_do_dia`):
- pede ao Hamilton as cobranças do mês do Pix Automático (ele cria as que faltam até 7 dias
  úteis antes do vencimento);
- no dia do vencimento (V), manda o `pix_do_mes` a quem paga o Pix mês a mês;
- em V + 7 sem pagamento, abre a pendência no Hamilton e manda o `mensalidade_em_aberto` ao
  terapeuta, ao supervisor e à coordenação, juntos. Cada um ganha a pendência no próprio
  `estado.pendencias`, e o modo equipe responde a [Tô ciente] e [Já foi pago].
Ao paciente não sai nenhum aviso de atraso. Quem fecha a pendência quando o pagamento cai é o
Hamilton, que recebe o aviso do Asaas (a Sofia não recebe).

O dia e cada cobrança ficam em `AvisoTratado`: nada sai duas vezes, nem com dois processos.
Só entram as conversas dos números de `numeros_sofia2`.
"""

import logging
from datetime import date, datetime, timedelta

from app.database import async_session
from app.models import Conversa
from app.services import config_negocio, contato, conversation, whatsapp_client
from app.services.hamilton_client import HamiltonClient, HamiltonError, para_wa_id
from app.sofia2 import estado as est
from app.sofia2 import modo_equipe, relogio
from app.sofia2.coordenadora import uma_linha
from app.sofia2.modelos import EstadoConversa
from app.sofia2.relogio import MESES
from app.sofia2.reconhecimento import _primeiro_nome
from app.sofia2.textos import textos

# O guia não dá prazo a essa pendência (o pagamento a fecha); o Hamilton pede um.
PRAZO_DA_PENDENCIA = timedelta(days=7)
MODELO_PIX_DO_MES = "pix_do_mes"
EM_ABERTO = "mensalidade_em_aberto"
# As de `motivo_saida_categoria` do contato dos 60 dias, para a análise semanal comparar.
CATEGORIAS_DEVOLUCAO = (
    "terapeuta",
    "valor",
    "horario",
    "ja_estava_melhor",
    "outro",
    "nao_disse",
)

logger = logging.getLogger(__name__)


async def pedir_cobrancas_pix_automatico(cliente: HamiltonClient) -> int:
    resp = await cliente._request("POST", "/api/v1/cobranca/tarefas/pix-automatico/")
    if resp.status_code != 200:
        raise HamiltonError(f"Tarefa do Pix Automático falhou ({resp.status_code})")
    return resp.json()["criadas"]


async def cobrancas_em_aberto(cliente: HamiltonClient) -> list[dict]:
    """Cobranças não pagas, já vencidas ou vencendo hoje, de mensalidades não encerradas e
    com paciente: `cobranca` (id no Asaas), `forma`, `vencimento` (ISO), `link` (fatura do
    Asaas), `conversa`, `paciente_id`, `paciente` (nome) e `terapeuta_id` (ou null)."""
    resp = await cliente._request("GET", "/api/v1/cobranca/cobrancas/em-aberto/")
    if resp.status_code != 200:
        raise HamiltonError(f"Cobranças em aberto falharam ({resp.status_code})")
    return resp.json()


def _nome(nome: str | None) -> str:
    """Variável de modelo nunca vai vazia: a Meta recusa."""
    return _primeiro_nome(nome) or "tudo bem"


def _equipe(
    contatos: list[dict], terapeuta_id: int | None
) -> tuple[list[tuple[dict, str]], str]:
    """(contato, papel) de terapeuta, supervisor e coordenação, sem número repetido, e o
    primeiro nome do terapeuta. Terapeuta fora da lista (inativo, ou nenhum): só a
    coordenação."""
    linha = next((c for c in contatos if c["terapeuta_id"] == terapeuta_id), None)
    pessoas = (
        [(linha["terapeuta"], "terapeuta"), (linha["supervisor"], "supervisor")]
        if linha
        else []
    )
    pessoas += [
        (c, "coordenacao") for c in (contatos[0]["coordenacao"] if contatos else [])
    ]
    vistos, unicos = set(), []
    for pessoa, papel in pessoas:
        numero = para_wa_id((pessoa or {}).get("whatsapp"))
        if numero and numero not in vistos:
            vistos.add(numero)
            unicos.append(({**pessoa, "whatsapp": numero}, papel))
    return unicos, _nome(linha and linha["terapeuta"]["nome"])


async def _preparar_em_aberto(
    db, cobranca: dict, conversa_id: int, pendencia_id: int, contatos
) -> list:
    """Põe a pendência no estado de cada destinatário e devolve o que enviar depois do commit:
    (conversa, valores do texto, botões)."""
    destinatarios, terapeuta = _equipe(contatos, cobranca["terapeuta_id"])
    paciente = cobranca["paciente"]
    primeiro = _nome(paciente)
    vencimento = date.fromisoformat(cobranca["vencimento"])
    botoes = [
        f"pend:{pendencia_id}:{b}" for b in textos()["mensalidade.em_aberto"].botoes
    ]
    envios = []
    for pessoa, papel in destinatarios:
        conversa = await modo_equipe.entregar_pendencia(
            db,
            pessoa["whatsapp"],
            {
                "id": pendencia_id,
                "tipo": EM_ABERTO,
                "quem": papel,
                "paciente": primeiro,
                "paciente_id": cobranca["paciente_id"],
                "conversa_id": conversa_id,
                "cobranca": cobranca["cobranca"],
            },
        )
        if conversa is None:
            continue
        valores = {
            "nome": _nome(pessoa["nome"]),
            "paciente": paciente,
            "data": f"{vencimento:%d/%m}",
            "primeiro nome": primeiro,
            "terapeuta": "você" if papel == "terapeuta" else terapeuta,
        }
        envios.append((conversa, valores, botoes))
    return envios


async def rodar_do_dia(hamilton: HamiltonClient, agora: datetime | None = None) -> None:
    """Uma vez por dia; com o Hamilton fora, nada fica marcado e a volta seguinte tenta de
    novo. Grava e faz commit antes de enviar: o que falhar no envio não sai de novo."""
    agora = (agora or relogio.agora()).astimezone(relogio.FUSO)
    if not relogio.pode_enviar(quando=agora):
        return
    hoje = agora.date()
    envios = []  # (conversa, modelo, nome do texto, valores, botões, link)
    async with async_session() as db:
        if await est.ja_tratado(db, "mensalidades", hoje.isoformat()):
            return
        try:
            await pedir_cobrancas_pix_automatico(hamilton)
        except HamiltonError as erro:
            logger.error("Relógio das mensalidades: %s", erro)
        try:
            cobrancas = await cobrancas_em_aberto(hamilton)
            contatos = (
                await hamilton._ler_sofia2("terapeutas/contatos/") if cobrancas else []
            )
        except HamiltonError as erro:
            logger.error("Relógio das mensalidades: %s", erro)
            return
        for cobranca in cobrancas:
            vencimento = date.fromisoformat(cobranca["vencimento"])
            if vencimento + timedelta(days=config_negocio.valor("mensalidade_em_aberto_dias")) <= hoje:
                origem = "em_aberto"
            elif vencimento == hoje and cobranca["forma"] == "pix_mes":
                origem = "pix_do_mes"
            else:
                continue
            conversa = cobranca["conversa"] and await db.get(
                Conversa, int(cobranca["conversa"])
            )
            if not conversa or not contato.na_lista(
                conversa.numero_whatsapp, "numeros_sofia2"
            ):
                continue
            marca = await db.begin_nested()
            if await est.ja_tratado(db, origem, cobranca["cobranca"]):
                await marca.commit()
                continue
            if origem == "pix_do_mes":
                await marca.commit()
                estado = await est.obter_ou_criar(db, conversa.id)
                valores = {
                    "nome": _nome(estado.nome),
                    "mês": MESES[vencimento.month - 1],
                }
                link = cobranca["link"].rstrip("/").rsplit("/", 1)[-1]
                envios.append(
                    (
                        conversa,
                        MODELO_PIX_DO_MES,
                        "mensalidade.pix_do_mes",
                        valores,
                        None,
                        link,
                    )
                )
                continue
            try:
                pendencia = await modo_equipe.abrir_pendencia(
                    hamilton,
                    {
                        "chave": f"{EM_ABERTO}:{cobranca['cobranca']}",
                        "tipo": EM_ABERTO,
                        "descricao": f"mensalidade que venceu em {vencimento:%d/%m} e não foi paga",
                        "quem": "terapeuta"
                        if cobranca["terapeuta_id"]
                        else "coordenacao",
                        "paciente": cobranca["paciente_id"],
                        **(
                            {"terapeuta": cobranca["terapeuta_id"]}
                            if cobranca["terapeuta_id"]
                            else {}
                        ),
                        "dat_prazo": (agora + PRAZO_DA_PENDENCIA).isoformat(),
                    },
                )
            except HamiltonError as erro:
                await marca.rollback()
                logger.error("Relógio das mensalidades: %s", erro)
                continue
            await marca.commit()
            for equipe, valores, botoes in await _preparar_em_aberto(
                db, cobranca, conversa.id, pendencia["pendencia_id"], contatos
            ):
                envios.append(
                    (equipe, EM_ABERTO, "mensalidade.em_aberto", valores, botoes, None)
                )
        await db.commit()
        for destino, modelo, nome, valores, botoes, link in envios:
            try:
                resposta = await whatsapp_client.enviar_template(
                    destino.numero_whatsapp,
                    modelo,
                    [uma_linha(v) for v in valores.values()],
                    botoes=botoes,
                    link=link,
                )
            except whatsapp_client.WhatsAppError:
                logger.error(
                    "Relógio das mensalidades: %s da conversa %s não saiu",
                    modelo,
                    destino.id,
                )
                continue
            (texto,) = textos()[nome].renderizar(valores)
            await conversation.registrar_mensagem_enviada(
                db,
                destino,
                texto,
                tipo="template",
                whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
            )
            await db.commit()


async def registrar_devolucao(db, estado: EstadoConversa, categoria: str) -> None:
    """Passo 4 do protocolo da devolução: a coordenadora registra, com uma categoria, o que
    ouviu na ligação. Só a categoria entra no evento (vai à análise semanal); o relato fica
    com ela. A devolução encerra a venda: quem volta a escrever recomeça (T4.17).

    Os outros passos são dela, à mão: estorno e cancelamento no Asaas, o comprovante com o
    convite para a ligação, o aviso ao terapeuta e o fim do vínculo no Hamilton."""
    if categoria not in CATEGORIAS_DEVOLUCAO:
        raise ValueError(f"categoria de devolução desconhecida: {categoria!r}")
    est.registrar_campos(estado, venda_encerrada_por="devolucao")
    await est.registrar_evento(
        db,
        estado.conversa_id,
        "devolucao",
        estado.fluxo,
        estado.etapa,
        {"categoria": categoria},
    )
