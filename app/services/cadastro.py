"""Cadastro do paciente no Hamilton. Usado pelo bot (tool) e pelo painel (botão).

Garante um telefone de contato válido (cai pro número do WhatsApp da conversa
quando a IA não coletou um número de verdade) e faz busca-antes-de-criar.
"""

import logging
import unicodedata
from datetime import date, datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.services import hamilton_client

logger = logging.getLogger(__name__)

# Fica em `dados_coletados` porque é dado do cadastro, não coluna nova: diz se o
# paciente foi CRIADO agora ou se a ficha dele já existia no Hamilton (mesmo
# telefone e mesmo nome). É o que decide se cabe pesquisa de linha de base — o
# ORS de entrada mede quem está começando, e quem já tem ficha lá em geral já
# começou. Ausente = não sabemos, e nesse caso não abordamos (conversas
# cadastradas antes desta chave existir não podem virar disparo retroativo).
CHAVE_CADASTRO_NOVO = "cadastro_novo"


def _normalizar_nome(nome: str | None) -> str:
    """Minúsculas, sem acento e espaços colapsados — pra comparar nomes."""
    n = unicodedata.normalize("NFKD", nome or "")
    n = "".join(c for c in n if not unicodedata.combining(c))
    return " ".join(n.lower().split())


def _match_por_nome(existentes: list[dict], nome: str | None) -> dict | None:
    """Entre os pacientes do MESMO telefone, acha um com o mesmo nome (mesma pessoa).

    Se o nome coletado bate com um existente, é a mesma pessoa voltando. Se não bate
    (ex.: o pai cadastrando o filho), é paciente novo — cria em vez de linkar.
    """
    alvo = _normalizar_nome(nome)
    if not alvo:
        return None
    for p in existentes:
        if _normalizar_nome(p.get("nome")) == alvo:
            return p
    return None


def _garantir_telefone(conversa: Conversa, dados: dict) -> dict:
    """Se o telefone de contato coletado for inválido/placeholder, usa o número
    do WhatsApp de onde o paciente está falando (sempre temos esse).

    Válido = brasileiro (10/11 dígitos) ou estrangeiro com + e DDI. O número do
    WhatsApp vai já na forma do Hamilton: ele tem DDI, e só aqui dá pra saber
    que "351912345678" é de Portugal (digitado, seria um número inválido)."""
    dados = dict(dados or {})
    tel = hamilton_client.normalizar_telefone(dados.get("telefone_contato"))
    if not hamilton_client.telefone_valido(tel):
        wa_id = conversa.numero_whatsapp
        # Brasileiro vai cru, como sempre foi (o cliente tira o 55 no envio);
        # estrangeiro ganha o "+", sem o qual o Hamilton não o reconhece.
        brasileiro = hamilton_client.telefone_valido(hamilton_client.normalizar_telefone(wa_id))
        dados["telefone_contato"] = wa_id if brasileiro else hamilton_client.telefone_do_whatsapp(wa_id)
    return dados


CHAVE_RESPONSAVEL_PEDIDO = "responsavel_pedido"


def idade(data_nascimento: str | None, hoje: date | None = None) -> int | None:
    """Idade em anos a partir de "AAAA-MM-DD". Ilegível: None."""
    try:
        nasc = date.fromisoformat(str(data_nascimento)[:10])
    except (TypeError, ValueError):
        return None
    hoje = hoje or date.today()
    return hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))


def falta_responsavel(conversa: Conversa, hoje: date | None = None) -> dict | None:
    """Menor de 18 sem o nome do responsável: segura o cadastro uma vez e manda
    pedir (Thainá, 04/12/2026). Na segunda tentativa cadastra de todo jeito:
    quem não quis dizer não pode ficar sem atendimento por isso."""
    dados = conversa.dados_coletados or {}
    anos = idade(dados.get("data_nascimento"), hoje)
    if anos is None or anos >= 18 or str(dados.get("nome_responsavel") or "").strip():
        return None
    if dados.get(CHAVE_RESPONSAVEL_PEDIDO):
        return None
    conversa.dados_coletados = {**dados, CHAVE_RESPONSAVEL_PEDIDO: True}
    return {
        "status": "falta_responsavel",
        "instrucao": (
            "O paciente é menor de idade e falta o nome completo do responsável (pai, mãe "
            "ou responsável legal). O cadastro ainda NÃO foi feito. Peça esse nome numa "
            "frase curta e, com a resposta, chame `cadastrar_paciente` de novo com "
            "`nome_responsavel`. Se quem escreve é o responsável, peça o nome dele."
        ),
    }


def _marcar_cadastro(conversa: Conversa, novo: bool) -> None:
    """Carimba quando o cadastro deu certo (ancora da pesquisa de linha de base).

    So na primeira vez: um reencontro meses depois nao pode reabrir a janela
    de baseline de alguem que ja e paciente ha tempos.

    `novo` guarda se o paciente foi criado agora ou se so linkamos uma ficha que
    ja existia (ver CHAVE_CADASTRO_NOVO).
    """
    if conversa.cadastrado_em is None:
        conversa.cadastrado_em = datetime.now(timezone.utc)
        conversa.dados_coletados = {
            **(conversa.dados_coletados or {}),
            CHAVE_CADASTRO_NOVO: bool(novo),
        }


def foi_cadastro_novo(conversa: Conversa) -> bool:
    """O paciente nasceu deste cadastro (não é ficha antiga relinkada)?"""
    return bool((conversa.dados_coletados or {}).get(CHAVE_CADASTRO_NOVO))


async def cadastrar_paciente(db: AsyncSession, conversa: Conversa) -> dict:
    """Tenta cadastrar a conversa no Hamilton (busca antes de criar).

    Atualiza `conversa.estado` e `conversa.paciente_hamilton_id`. Não comita
    (quem chama decide). Devolve o resultado (status + paciente_id/erro).
    """
    dados = _garantir_telefone(conversa, conversa.dados_coletados or {})
    conversa.dados_coletados = dados  # persiste o telefone corrigido
    if conversa.desconto_valor:
        # O valor menor mora na conversa, não nos dados: vai junto para a ficha.
        dados = {**dados, hamilton_client.CHAVE_VALOR_COMBINADO: conversa.desconto_valor}

    client = hamilton_client.get_hamilton_client()
    try:
        existentes = await client.buscar_paciente_por_telefone(dados.get("telefone_contato"))
        mesmo = _match_por_nome(existentes, dados.get("nome_completo"))
        if mesmo:
            # Mesma pessoa voltando: linka e atualiza a ficha (não trava se falhar).
            pid = mesmo.get("pk_paciente")
            conversa.paciente_hamilton_id = pid
            conversa.estado = "cadastrado"
            _marcar_cadastro(conversa, novo=False)
            atualizacao = hamilton_client.mapear_dados_update(dados, mesmo)
            if atualizacao:
                try:
                    await client.atualizar_paciente(pid, atualizacao)
                except hamilton_client.HamiltonError as exc:
                    logger.warning("Não atualizei o paciente %s no reencontro: %s", pid, exc)
            await db.flush()
            return {"status": "atualizado", "paciente_id": pid}

        # Telefone novo OU nome diferente no mesmo telefone (ex.: pai cadastrando
        # o filho) -> é um paciente novo, cria um registro.
        criado = await client.criar_paciente(dados)
        conversa.paciente_hamilton_id = criado.get("pk_paciente")
        conversa.estado = "cadastrado"
        _marcar_cadastro(conversa, novo=True)
        await db.flush()
        return {"status": "cadastrado", "paciente_id": conversa.paciente_hamilton_id}
    except hamilton_client.HamiltonError as exc:
        logger.error(f"Hamilton falhou no cadastro da conversa {conversa.id}: {exc}")
        conversa.estado = "cadastro_pendente"
        await db.flush()
        return {"status": "cadastro_pendente", "erro": str(exc)}
