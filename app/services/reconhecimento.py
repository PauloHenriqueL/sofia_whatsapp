"""A Sofia reconhece, pelo telefone, quem já tem ficha no Hamilton.

Até 29/11/2026 ela tratava todo número novo como lead. Paciente em atendimento
que escrevia para trocar de terapeuta ou parar recebia a apresentação da Allos e
o pedido de nome, nascimento e horários, e só era reconhecido se chegasse ao
cadastro com o mesmo nome da ficha.

**Como funciona.** No primeiro turno de uma conversa sem ficha, o código pergunta
ao Hamilton quem tem aquele telefone (uma vez por conversa). Se houver alguém, o
modelo recebe a lista e pergunta à pessoa se é ela ("Você é a Ana, que já faz
terapia com a gente?"). No turno seguinte, **o código lê a resposta** numa
chamada curta ao modelo e liga a conversa à ficha, ou segue como pessoa nova.

**Por que a leitura é do código, e não uma ferramenta do modelo.** Foi a primeira
versão: o modelo fazia a pergunta, ouvia "sim, sou eu" e não chamava a
ferramenta. No laboratório de 29/11/2026 isso aconteceu em duas de três
conversas, e a Sofia ficou repetindo "posso seguir?" sem sair do lugar.

**O que a Sofia diz e o que não diz.** Só o primeiro nome e a situação (em
atendimento, aguardando início, pausado, encerrado). Quem tem o aparelho na mão
não é necessariamente o paciente (celular da mãe, número reciclado), então nada
de nascimento, endereço ou nome de terapeuta antes de a pessoa confirmar.

**Por que a confirmação liga a conversa com cuidado.** `paciente_hamilton_id`
preenchido é o que a cobrança automática procura. Quem já está em atendimento
não pode receber a cobrança de "primeira mensalidade", e de quem ainda aguarda
início a Sofia não sabe o valor combinado nem se é parceria: a confirmação
marca a cobrança como resolvida para todo reconhecido. E
`cadastrado_em` fica vazio de propósito: é ele que dispara a pesquisa de entrada
e o pedido de encaminhamento, e nenhum dos dois cabe a quem já era paciente.
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.services import cadastro, contato, hamilton_client

logger = logging.getLogger(__name__)

# O que o Hamilton respondeu sobre este número. Presente = já perguntamos.
CHAVE = "fichas_no_hamilton"
# Situação da ficha confirmada (fica para os turnos seguintes).
CHAVE_STATUS = "paciente_status"
# Marca de que a conversa foi ligada a uma ficha que já existia. Os Resultados
# usam para não contar paciente antigo como pessoa nova que virou cadastro.
CHAVE_RECONHECIDO = "paciente_reconhecido"

SITUACOES = {
    "ATIVO": "em atendimento",
    "AGUARDANDO_INICIO": "com cadastro feito, aguardando a primeira sessão",
    "PAUSADO": "com o atendimento pausado",
    "FINALIZADO": "que já fez terapia com a gente",
}

# Como a Sofia segue depois que a pessoa confirma, por situação.
_COMO_SEGUIR = {
    "ATIVO": (
        "Ela é paciente em atendimento. Não apresente a Allos, não fale de preço de "
        "entrada e não cadastre. Pergunte como pode ajudar. Troca de terapeuta, parar, "
        "remarcar ou cobrança: passe com `escalar_para_thaina`, motivo `ja_paciente`, "
        "sem pedir dado nenhum (a ficha já existe)."
    ),
    "AGUARDANDO_INICIO": (
        "Ela já tem cadastro e está esperando a coordenadora combinar a primeira "
        "sessão. Não cadastre de novo. Se ela quer saber do andamento ou mudar algum "
        "dado, passe com `escalar_para_thaina`, motivo `ja_paciente`."
    ),
    "PAUSADO": (
        "Ela está com o atendimento pausado. Não cadastre de novo. Se quer voltar ou "
        "encerrar, passe com `escalar_para_thaina`, motivo `ja_paciente`."
    ),
    "FINALIZADO": (
        "Ela já fez terapia na Allos e a ficha continua lá. Não cadastre de novo. Se "
        "quer voltar, diga que é só combinar o horário e passe com "
        "`escalar_para_thaina`, motivo `ja_paciente`, com os horários que ela disser."
    ),
}


def _primeiro_nome(nome: str | None) -> str:
    partes = (nome or "").split()
    return partes[0].capitalize() if partes else "(sem nome)"


def _telefones_para_buscar(numero: str) -> list[str]:
    """As formas do número no padrão do Hamilton, com e sem o nono dígito."""
    formas = contato._formas_do_celular(numero) or {numero}
    return sorted({hamilton_client.telefone_do_whatsapp(f) for f in formas} - {""})


async def conferir(db: AsyncSession, conversa: Conversa) -> None:
    """Pergunta ao Hamilton, uma vez por conversa, quem tem este telefone.

    Hamilton fora não grava nada: a pergunta é refeita no turno seguinte.
    """
    dados = conversa.dados_coletados or {}
    if conversa.paciente_hamilton_id is not None or conversa.eh_terapeuta or CHAVE in dados:
        return
    cliente = hamilton_client.get_hamilton_client()
    achados: dict[int, dict] = {}
    try:
        for telefone in _telefones_para_buscar(conversa.numero_whatsapp):
            for p in await cliente.buscar_paciente_por_telefone(telefone):
                pid = p.get("pk_paciente")
                if isinstance(pid, int):
                    achados[pid] = {
                        "id": pid,
                        "nome": str(p.get("nome") or "")[:120],
                        "status": str(p.get("status_atendimento") or ""),
                    }
    except hamilton_client.HamiltonError as exc:
        logger.warning("Reconhecimento: Hamilton não respondeu (%s); tenta no próximo turno", exc)
        return
    except Exception:  # noqa: BLE001 - reconhecer é conveniência, não pode derrubar o turno
        logger.exception("Reconhecimento: falha inesperada na conversa %s", conversa.id)
        return
    conversa.dados_coletados = {
        **dados,
        CHAVE: {
            "conferido_em": datetime.now(timezone.utc).isoformat(),
            "fichas": list(achados.values()),
            "resposta": None,
        },
    }
    await db.flush()
    if achados:
        logger.info("Conversa %s: %s ficha(s) no Hamilton com este telefone", conversa.id, len(achados))


def pendente(conversa: Conversa) -> list[dict]:
    """As fichas que a Sofia ainda precisa confirmar com a pessoa (vazio = nada)."""
    if conversa.paciente_hamilton_id is not None:
        return []
    registro = (conversa.dados_coletados or {}).get(CHAVE) or {}
    if registro.get("resposta") is not None:
        return []
    return list(registro.get("fichas") or [])


def nota_de_confirmacao(fichas: list[dict]) -> str:
    linhas = "\n".join(
        f"- {_primeiro_nome(f.get('nome'))}, {SITUACOES.get(f.get('status'), 'com cadastro na Allos')}"
        for f in fichas
    )
    return (
        "Este número de WhatsApp já tem cadastro na Allos:\n"
        f"{linhas}\n"
        "Nesta resposta, antes de qualquer outra coisa, reconheça em uma frase o que a "
        "pessoa disse e pergunte, numa pergunta curta, se ela é essa pessoa (havendo "
        "mais de uma, pergunte qual delas). Diga só o primeiro nome e a situação. Não "
        "diga data de nascimento, endereço nem nome de terapeuta. Não apresente a "
        "Allos, não fale de preço e não peça dados nesta resposta: a pergunta de "
        "confirmação é a única pergunta dela."
    )


INSTRUCAO_LEITURA = """Uma atendente perguntou a uma pessoa, pelo WhatsApp, se ela é alguém que já tem cadastro. Leia a conversa e diga o que a pessoa respondeu.

Cadastros deste número:
{fichas}

Devolva SÓ um JSON, sem texto em volta:
- {{"resposta": "sim", "paciente_id": N}} se a pessoa confirmou que é quem está no cadastro N;
- {{"resposta": "nao"}} se ela disse que não é, que o número é novo, ou que é outra pessoa (por exemplo, a mãe de quem está no cadastro pedindo atendimento para si);
- {{"resposta": "indefinido"}} se ela ainda não respondeu à pergunta.

Quem escreve em nome de quem está no cadastro (a mãe tratando da terapia do filho cadastrado) conta como "sim" para o cadastro do filho."""


async def ler_resposta(db: AsyncSession, conversa: Conversa, historico: list[dict]) -> str | None:
    """No turno seguinte à pergunta: lê o que a pessoa respondeu e aplica.

    Devolve a nota que o modelo recebe neste turno (ou None se nada mudou).
    Falha do modelo não derruba o turno: a pergunta continua pendente.
    """
    registro = dict((conversa.dados_coletados or {}).get(CHAVE) or {})
    fichas = pendente(conversa)
    if not fichas or not registro.get("perguntado"):
        return None
    from app.services import llm_client

    lista = "\n".join(f"- cadastro {f.get('id')}: {_primeiro_nome(f.get('nome'))}" for f in fichas)
    transcricao = "\n".join(
        f"{'Pessoa' if m.get('role') == 'user' else 'Atendente'}: {m.get('content')}"
        for m in historico[-8:]
        if m.get("role") in ("user", "assistant") and m.get("content")
    )
    leitura: dict = {}
    try:
        resposta = await llm_client.get_llm_client().gerar_resposta(
            [{"role": "user", "content": transcricao}],
            system_prompt=INSTRUCAO_LEITURA.format(fichas=lista),
        )
        bruto = (resposta.texto or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        lido = json.loads(bruto)
        if isinstance(lido, dict):
            leitura = lido
    except (llm_client.LLMError, json.JSONDecodeError):
        logger.warning("Reconhecimento: não consegui ler a resposta na conversa %s", conversa.id)

    if leitura.get("resposta") == "sim":
        resultado = await confirmar(db, conversa, {"paciente_id": leitura.get("paciente_id")})
        if resultado.get("status") == "paciente_confirmado":
            return None  # `nota_de_paciente` já cobre este turno e os seguintes
    if leitura.get("resposta") == "nao":
        await confirmar(db, conversa, {"nao_e_nenhum": True})
        return (
            "A pessoa disse que não é quem está no cadastro deste número. Siga o "
            "atendimento normal, como com qualquer pessoa nova, e não comente o cadastro."
        )
    # Não respondeu (ou a leitura falhou): pergunta mais uma vez e desiste.
    tentativas = int(registro.get("tentativas") or 0) + 1
    if tentativas >= 2:
        await confirmar(db, conversa, {"nao_e_nenhum": True})
        return None
    registro["tentativas"] = tentativas
    conversa.dados_coletados = {**(conversa.dados_coletados or {}), CHAVE: registro}
    await db.flush()
    return None


async def marcar_perguntado(db: AsyncSession, conversa: Conversa) -> None:
    """Fim do turno em que a nota de confirmação foi ao modelo: a pergunta saiu."""
    if not pendente(conversa):
        return
    dados = dict(conversa.dados_coletados or {})
    registro = dict(dados.get(CHAVE) or {})
    if registro.get("perguntado"):
        return
    registro["perguntado"] = True
    conversa.dados_coletados = {**dados, CHAVE: registro}
    await db.flush()


def nota_de_paciente(conversa: Conversa) -> str | None:
    """Nos turnos depois da confirmação: lembra o modelo de quem é a pessoa."""
    dados = conversa.dados_coletados or {}
    status = dados.get(CHAVE_STATUS)
    if not dados.get(CHAVE_RECONHECIDO) or status not in _COMO_SEGUIR:
        return None
    return "Esta pessoa confirmou que já tem ficha na Allos. " + _COMO_SEGUIR[status]


async def confirmar(db: AsyncSession, conversa: Conversa, argumentos: dict) -> dict:
    """Aplica a resposta da pessoa. O id só vale se veio da lista do Hamilton."""
    dados = dict(conversa.dados_coletados or {})
    registro = dict(dados.get(CHAVE) or {})
    fichas = {f.get("id"): f for f in registro.get("fichas") or []}

    if argumentos.get("nao_e_nenhum") is True:
        registro["resposta"] = "nao"
        conversa.dados_coletados = {**dados, CHAVE: registro}
        await db.flush()
        return {
            "status": "nao_e_paciente_da_ficha",
            "instrucao": (
                "Siga o atendimento normal, como com qualquer pessoa nova. Não comente a "
                "ficha nem diga de quem ela é."
            ),
        }

    try:
        pid = int(argumentos.get("paciente_id"))
    except (TypeError, ValueError):
        pid = None
    ficha = fichas.get(pid)
    if ficha is None:
        return {
            "status": "paciente_id_invalido",
            "instrucao": "Use um `paciente_id` da lista deste número, ou `nao_e_nenhum: true`.",
        }

    status = ficha.get("status") or ""
    registro["resposta"] = "sim"
    conversa.paciente_hamilton_id = pid
    conversa.estado = "cadastrado"
    conversa.dados_coletados = {
        **dados,
        CHAVE: registro,
        "nome_completo": dados.get("nome_completo") or ficha.get("nome"),
        CHAVE_STATUS: status,
        CHAVE_RECONHECIDO: True,
        cadastro.CHAVE_CADASTRO_NOVO: False,
    }
    # Ninguém reconhecido entra na cobrança automática, nem quem ainda aguarda a
    # primeira sessão. A Sofia não fez este cadastro e não sabe o combinado: a
    # ficha pode ser de parceria (R$ 0) ou ter outro valor, e a cobrança lê isso
    # dos dados da conversa, que aqui estão vazios. Cobrar convênio seria pior
    # do que deixar a cobrança com a equipe.
    if conversa.cobranca_resolvida_em is None:
        conversa.cobranca_resolvida_em = datetime.now(timezone.utc)
    await db.flush()
    logger.info("Conversa %s ligada à ficha %s do Hamilton (reconhecida pelo telefone)", conversa.id, pid)
    return {
        "status": "paciente_confirmado",
        "situacao": SITUACOES.get(status, "com cadastro na Allos"),
        "instrucao": _COMO_SEGUIR.get(
            status, "Ela já tem ficha. Não cadastre de novo; pergunte como pode ajudar."
        ),
    }
