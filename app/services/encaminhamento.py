"""Encaminhamento assistido: do pedido do paciente ao "Aceito" do terapeuta.

O objetivo é tirar da Thainá o trabalho de entrar no Hamilton e ligar paciente
a terapeuta. O caminho:

1. A rodada do cron extrai do que o paciente contou os critérios estruturados
   (formato, abordagem, horários) e registra o pedido no Hamilton
   (`registrar_pedidos`). A Thainá é avisada.
2. Na aba Hoje, a Thainá vê os terapeutas que servem — o Hamilton ordena — e
   escolhe um horário. O Hamilton reserva; a Sofia manda ao paciente o template
   `proposta_horario_paciente` (`propor_ao_paciente`).
3. Toque do paciente (`tratar_botao_paciente`): "Pode ser" manda ao terapeuta o
   template `encaminhamento_terapeuta`; "Prefiro outro" devolve à Thainá.
4. Toque do terapeuta (`tratar_botao_terapeuta`): "Aceito" faz o Hamilton gravar
   o vínculo, a sessão na grade e o Match. "Não aceito" devolve à Thainá e abre
   espaço para ele escrever o motivo, que é opcional (`capturar_motivo`).

**Quem guarda o estado e a reserva é o Hamilton**, dono da grade: uma reserva
que só existisse aqui não impediria outra tela de lá de alocar por cima. As
variáveis dos templates também vêm prontas de lá. A trava geral
(`ENCAMINHAMENTO_ATIVO`) também é do Hamilton: desligada, a rodada não faz nada.

Os códigos dos botões são "<código>:<id do encaminhamento>". Os do paciente
começam com `prop_`, os do terapeuta com `enc_`.

**Duas propostas (23/11/2026).** A Thainá pode escolher um 2º horário: o
Hamilton reserva os dois no mesmo encaminhamento e devolve a 2ª em
`mensagens.paciente_alternativa`. Saem dois templates iguais, cada um com os
seus botões — os da 2ª são `prop_sim2`/`prop_nao2`. "Pode ser" numa solta a
outra; "Prefiro outro" numa deixa a outra de pé (só a última recusa devolve o
caso à equipe). As que ainda esperam resposta ficam em `CHAVE_OPCOES`, que é o
que deixa a resposta ESCRITA perguntar "qual das duas?" quando precisa.
"""

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session
from app.models import Conversa
from app.services import conversation, escalation, hamilton_client, llm_client, whatsapp_client
from app.utils import mascarar_telefone

logger = logging.getLogger(__name__)

# Marca em `dados_coletados`: o pedido desta conversa já foi registrado no
# Hamilton (id do encaminhamento) ou não cabia (paciente antigo voltando).
CHAVE_PEDIDO = "encaminhamento_pedido"
# Só cadastros recentes viram pedido. Sem isto, ligar a trava faria a primeira
# rodada extrair critérios de toda conversa antiga — uma chamada de LLM cada.
JANELA_PEDIDO = timedelta(days=14)
PEDIDOS_POR_RODADA = 10

TEXTO_PACIENTE_SIM = (
    "Combinado! Já avisamos quem vai te atender. Assim que a confirmação chegar, "
    "te mandamos uma mensagem por aqui."
)
TEXTO_PACIENTE_NAO = (
    "Tudo bem! Vamos procurar outro horário e te mandamos uma nova proposta por aqui. "
    "Se quiser, me conta o que não funcionou nessa (o dia, o horário, outra coisa), "
    "que a equipe já leva em conta."
)
TEXTO_PROPOSTA_VENCIDA = (
    "Essa proposta não está mais valendo. Nossa equipe vai te mandar uma nova em breve."
)
# Duas propostas (23/11/2026): a equipe pode mandar duas opções e o paciente
# escolhe uma. Cada uma é um template com os próprios botões.
TEXTO_DUAS_OPCOES = (
    "Te mandei duas opções de horário. É só tocar em \"Pode ser\" na que preferir."
)
TEXTO_OPCAO_DESCARTADA = (
    "Tudo bem, essa fica de fora. A outra opção continua reservada pra você: "
    "se ela servir, é só tocar em \"Pode ser\" nela."
)
TEXTO_OPCAO_FECHADA = (
    "Essa opção não está mais valendo, mas a outra continua reservada pra você: "
    "se ela servir, é só tocar em \"Pode ser\" nela."
)
TEXTO_QUAL_OPCAO = "Qual das duas opções você prefere?"
TEXTO_JA_ESCOLHEU = (
    "Você já escolheu a outra opção, e é ela que vale. Se quiser trocar, me fala por aqui."
)
# Com prazo: sem ele o paciente fica esperando no escuro (decisão dos gestores,
# 18/11/2026). Quem chama é dito pelo primeiro nome: "quem vai te atender" lia
# como uma segunda pessoa (23/11), e "ele/ela" marcaria um gênero que o Hamilton
# não informa.
#
# Depois do match a conversa com a Sofia fica parada até a 1ª sessão, e a
# pessoa não sabia o que vinha (23/11): agora a mesma mensagem conta que a Sofia
# volta depois da sessão (a pesquisa da 1ª sessão: como foi e se quer seguir com
# o mesmo terapeuta) e que a mensalidade é acertada ali (a cobrança da Demanda D
# só começa com a 1ª consulta realizada). Parceria não paga: sem essa frase.
PRAZO_CONTATO_TERAPEUTA = "24 horas"
TEXTO_PACIENTE_CONFIRMADO = (
    "Tudo certo! {terapeuta} confirmou o seu atendimento, e a primeira sessão é {quando}. "
    "Antes disso, {primeiro_nome} vai te chamar aqui no WhatsApp em até "
    f"{PRAZO_CONTATO_TERAPEUTA} para se apresentar e confirmar a sessão."
)
TEXTO_DEPOIS_DA_SESSAO = (
    "Depois dessa primeira sessão, eu volto a falar com você por aqui pra saber como "
    "foi e se você quer continuar com {primeiro_nome}."
)
TEXTO_MENSALIDADE_DEPOIS = (
    " É nesse momento também que a gente acerta a mensalidade: nada é cobrado antes "
    "da primeira sessão."
)
TEXTO_AGRADECIMENTO = (
    "Obrigada por escolher a Allos! Se surgir qualquer dúvida até lá, é só me chamar aqui."
)


# Neuro: é a conversa inicial, online e gratuita (Thainá, 28/12/2026).
TEXTO_NEURO_CONFIRMADO = (
    "Tudo certo! {profissional} confirmou a sua conversa inicial sobre a avaliação "
    "neuropsicológica: {quando}, online e gratuita. Antes disso, {primeiro_nome} vai te "
    f"chamar aqui no WhatsApp em até {PRAZO_CONTATO_TERAPEUTA} para se apresentar e "
    "combinar o acesso."
)


def texto_paciente_confirmado(
    terapeuta: str, quando: str, parceria: bool = False, neuro: bool = False
) -> str:
    nome = (terapeuta or "").strip()
    primeiro = nome.split()[0] if nome else "quem vai te atender"
    if neuro:
        # Equipe da neuro: sem "sessão", sem mensalidade (18/12/2026).
        confirmado = TEXTO_NEURO_CONFIRMADO.format(
            profissional=nome or "Quem vai te atender", quando=quando, primeiro_nome=primeiro)
        return "\n\n".join([confirmado, TEXTO_AGRADECIMENTO])
    depois = TEXTO_DEPOIS_DA_SESSAO.format(
        primeiro_nome=primeiro if nome else "o mesmo terapeuta")
    if not parceria:
        depois += TEXTO_MENSALIDADE_DEPOIS
    confirmado = TEXTO_PACIENTE_CONFIRMADO.format(
        terapeuta=nome or "Quem vai te atender", quando=quando, primeiro_nome=primeiro)
    return "\n\n".join([confirmado, depois, TEXTO_AGRADECIMENTO])


# O paciente ouviu que vai ser chamado em até 24h: o terapeuta precisa saber disso.
TEXTO_TERAPEUTA_ACEITO = (
    "Obrigado! O atendimento de {paciente} já está registrado com você no Hamilton, "
    "com a primeira sessão na sua grade ({quando}). Chame {paciente} no WhatsApp em até "
    f"{PRAZO_CONTATO_TERAPEUTA} para se apresentar e confirmar a primeira sessão."
)
TEXTO_NEURO_ACEITO = (
    "Obrigada! A conversa inicial com {paciente} está na sua agenda: {quando}. "
    f"Chame {{paciente}} no WhatsApp em até {PRAZO_CONTATO_TERAPEUTA} para se apresentar "
    "e enviar o link."
)
# Pede o motivo sem dizer que é opcional (Thainá, 03/12/2026): ajuda a acertar
# os próximos encaminhamentos. Não responder não trava nada.
TEXTO_TERAPEUTA_RECUSOU = (
    "Ok! Vamos encaminhar para outro terapeuta. Pode me contar por aqui o que impediu "
    "você de atender? Isso ajuda a equipe a acertar nos próximos encaminhamentos."
)
TEXTO_MOTIVO_OBRIGADO = "Obrigado, já repassamos para a equipe."
# Motivo de horário (Thainá, 03/12/2026): o horário oferecido não existia mais
# de verdade. Pede para o terapeuta atualizar "Meus Horários" no Hamilton, que é
# de onde a tela de encaminhamento tira os horários livres.
TEXTO_MOTIVO_HORARIO = (
    "Obrigado por avisar. Para a equipe não te oferecer de novo um horário que você "
    "não tem mais, atualize seus horários livres em \"Meus Horários\", no Hamilton:\n"
    "https://hamilton-v2.onrender.com/api/v1/meus-horarios/\n\n"
    "É de lá que a equipe tira os horários na hora de encaminhar."
)
INSTRUCAO_MOTIVO_HORARIO = (
    "Um terapeuta recusou um paciente encaminhado e escreveu o motivo, que vem a seguir. "
    "O motivo tem a ver com horário, dia, agenda ou falta de tempo naquele horário? "
    "Exemplos de SIM: \"não tenho mais esse horário\", \"já tenho um compromisso\", "
    "\"esse dia não dá\", \"fechei com outro paciente nesse horário\". Exemplos de NAO: "
    "\"não atendo esse perfil\", \"estou sem vaga\", \"vou sair da Allos\". "
    "Responda só SIM ou NAO."
)
TEXTO_SLOT_TOMADO = (
    "Esse horário foi ocupado na sua agenda enquanto esperávamos a resposta, então o "
    "encaminhamento não pôde ser concluído. A equipe vai falar com você."
)
# Vai ao TERAPEUTA, direto (sem `saida.sem_nome_da_equipe`): o nome da Thainá
# pode aparecer. Até 30/11/2026 dizia "fale com o Alan ou o Victor".
TEXTO_ENCAMINHAMENTO_FECHADO = (
    "Esse encaminhamento não está mais aberto. Se tiver dúvida, fale com a Thainá."
)

# Marcas em `dados_coletados` para a resposta ESCRITA à proposta (18/11/2026).
# Sem elas, "não, esse horário não dá" caía na IA, que só sabia escalar: o
# Hamilton nunca ficava sabendo da recusa e o paciente sumia da fila "Pacientes
# esperando terapeuta" até a reserva vencer. Enquanto a proposta está aberta a IA
# ganha `responder_proposta`; depois de uma recusa sem motivo, ganha
# `registrar_motivo_recusa` (ver `ferramentas_da_conversa`).
CHAVE_PROPOSTA = "proposta_aberta"
CHAVE_RECUSA_SEM_MOTIVO = "recusa_sem_motivo"
# Com duas propostas: {"1": "Tácia Teste, terça, 17/11, às 19h", "2": ...}, só
# as que ainda esperam resposta. Diz ao modelo quais são e evita perguntar
# "qual delas?" quando só sobrou uma.
CHAVE_OPCOES = "proposta_opcoes"
# A opção que o paciente escolheu: o toque no "Pode ser" da OUTRA, depois,
# recebe "você já escolheu", não "a proposta venceu".
CHAVE_ESCOLHIDA = "proposta_escolhida"

# O terapeuta que tocou em "Não aceito" tem um tempo para escrever o motivo. Na
# memória de propósito: o motivo é opcional, e perdê-lo num restart custa só o
# texto. Fora desse tempo, o que ele escrever volta a receber a resposta fixa.
_TEMPO_PARA_MOTIVO = 2 * 3600
_aguardando_motivo: dict[str, tuple[int, float]] = {}
# Reentrega da Meta e toque duplo não podem virar duas respostas.
_WAMID_GUARDADO_SEGUNDOS = 3600
_wamids_vistos: dict[str, float] = {}


def ler_botao(payload: str | None, prefixo: str) -> tuple[str, int] | None:
    """'prop_sim:42' → ('prop_sim', 42), se começar com `prefixo`."""
    if not payload or not payload.startswith(prefixo):
        return None
    codigo, _, enc_id = payload.partition(":")
    return (codigo, int(enc_id)) if enc_id.isdigit() else None


def botao_da_mensagem(mensagem: dict, prefixo: str) -> tuple[str, int] | None:
    """O botão de encaminhamento tocado nesta mensagem do webhook, se houver.

    O botão de template chega como `type: button`. O da proposta mandada dentro
    da janela (texto com botões) chega como `interactive.button_reply`, que o
    webhook já trocou por texto mas mantém na mensagem."""
    if mensagem.get("type") == "button":
        payload = (mensagem.get("button") or {}).get("payload")
    else:
        interativo = mensagem.get("interactive")
        resposta = interativo.get("button_reply") if isinstance(interativo, dict) else None
        payload = resposta.get("id") if isinstance(resposta, dict) else None
    return ler_botao(payload, prefixo) if isinstance(payload, str) else None


def _ja_visto(wamid: str | None) -> bool:
    agora = time.monotonic()
    for chave, quando in list(_wamids_vistos.items()):
        if agora - quando >= _WAMID_GUARDADO_SEGUNDOS:
            del _wamids_vistos[chave]
    if not wamid:
        return False
    if wamid in _wamids_vistos:
        return True
    _wamids_vistos[wamid] = agora
    return False


def opcao_do_botao(codigo: str) -> int:
    """'prop_sim2' / 'prop_nao2' → 2; os botões de sempre → 1."""
    return 2 if codigo.endswith("2") else 1


# Thainá, 02/12/2026: "Esse horário funciona?" levou a Taís a dizer "Funciona"
# antes de saber quem era o terapeuta. A pergunta agora cobre os dois. Vale só
# para a mensagem que a Sofia escreve (janela aberta): o template mora na Meta.
PERGUNTA_PROPOSTA = "Esse horário e esse terapeuta funcionam para você?"
# Horário diferente do que a pessoa pediu: dizer que é o mais próximo e abrir
# espaço para ela mandar outros (Thainá, 02/12/2026).
AVISO_APROXIMADO = "Esse foi o horário livre mais próximo do que você pediu."
CONVITE_OUTROS_HORARIOS = (
    'Se não der, é só tocar em "Quero outro horário" e me contar outros dias e '
    "horários em que você consegue."
)


# Nova escolha depois de o terapeuta recusar (ou de a equipe cancelar a
# proposta que esperava o terapeuta). Thainá, 03/12/2026: o paciente precisa
# saber, com cuidado, por que está recebendo outra proposta. Sem culpar
# ninguém e sem expor o motivo: "não vai ter disponibilidade".
RECUSAS_DO_TERAPEUTA = ("recusado_terapeuta", "cancelado")
TEXTO_REESCOLHA = (
    "{nome}, precisamos rever o seu encaminhamento: quem estava previsto para te atender "
    "não vai ter disponibilidade. Sinto muito pelo vai e volta. Já separamos outra "
    "opção com carinho para você:"
)


# Recado da equipe na proposta (Thainá, 03/12/2026): uma caixa opcional na
# tela de escolha. Com a janela aberta entra na própria proposta; fechada, fica
# em `dados_coletados[CHAVE_RECADO]` e sai quando a pessoa responder.
CHAVE_RECADO = "recado_proposta"
TAMANHO_RECADO = 500


def limpar_recado(texto: str | None) -> str:
    return " ".join((texto or "").split())[:TAMANHO_RECADO]


def texto_da_proposta(
    variaveis: list[str],
    opcao: int | None = None,
    saudacao: bool = True,
    aproximado: bool = False,
    reescolha: bool = False,
    recado: str = "",
    neuro: bool = False,
) -> str:
    """O texto da proposta. Com `saudacao`, é o do template
    `proposta_horario_paciente` (o corpo mora na Meta; aqui é só para o painel
    mostrar o que o paciente recebeu). Sem, é a mensagem com botões que sai no
    meio da conversa. Com duas, `opcao` numera. `aproximado` (só sem saudação)
    diz que é o horário mais próximo do pedido e convida a mandar outros."""
    nome, terapeuta, quando = (list(variaveis) + ["", "", ""])[:3]
    if neuro:
        return _texto_neuro(nome, terapeuta, quando, opcao, saudacao, aproximado, recado)
    if saudacao:
        abertura = (f"[Opção {opcao} de 2]\n" if opcao else "") + f"Olá, {nome}! Encontramos"
        return (
            f"{abertura} um horário para a sua terapia na Allos:\n\n"
            f"Terapeuta: {terapeuta}\nPrimeira sessão: {quando}\n\n"
            "Esse horário funciona para você?"
        )
    abertura = f"Opção {opcao} de 2: encontramos" if opcao else "Encontramos"
    partes = [
        f"{abertura} um horário para a sua terapia na Allos:",
        f"Terapeuta: {terapeuta}\nPrimeira sessão: {quando}",
    ]
    if reescolha and opcao in (None, 1):
        aviso = (TEXTO_REESCOLHA.format(nome=nome.strip()) if nome.strip()
                 else TEXTO_REESCOLHA.replace("{nome}, p", "P"))
        partes[0] = aviso if not opcao else f"{aviso}\n\nOpção 1 de 2:"
    if recado:
        partes.append(recado)
    if aproximado:
        partes.append(AVISO_APROXIMADO)
        partes.append(f"{PERGUNTA_PROPOSTA} {CONVITE_OUTROS_HORARIOS}")
    else:
        partes.append(PERGUNTA_PROPOSTA)
    return "\n\n".join(partes)


# Equipe da neuro (Thainá, 28/12/2026): "conversa inicial", online e gratuita,
# sem a palavra terapia. O Hamilton marca a mensagem com `neuro` e manda o
# template `proposta_conversa_neuro`; aqui é o mesmo texto, para a conversa aberta.
PERGUNTA_NEURO = "Funciona para você?"


def _texto_neuro(nome, profissional, quando, opcao, saudacao, aproximado, recado) -> str:
    frase = (f"Sua conversa inicial sobre a avaliação neuropsicológica, com a psicóloga "
             f"{profissional}, ficou reservada para {quando}. Ela é online e gratuita.")
    if opcao:
        frase = f"Opção {opcao} de 2: {frase[0].lower()}{frase[1:]}"
    if saudacao:
        return f"Olá, {nome}! {frase}\n\n{PERGUNTA_NEURO}"
    partes = [frase]
    if recado:
        partes.append(recado)
    if aproximado:
        partes.append(AVISO_APROXIMADO)
        partes.append(f"{PERGUNTA_NEURO} {CONVITE_OUTROS_HORARIOS}")
    else:
        partes.append(PERGUNTA_NEURO)
    return "\n\n".join(partes)


def horario_aproximado(criterios: dict | None, dia_semana, hora_inicio) -> bool:
    """O horário escolhido não é um dos que a pessoa pediu. Sem horário pedido
    (ou sem o escolhido), não há o que comparar: não é aproximado."""
    pedidos = (criterios or {}).get("horarios") or []
    if not pedidos or dia_semana is None or not hora_inicio:
        return False
    escolhido = (int(dia_semana), str(hora_inicio)[:5])
    return escolhido not in {
        (h.get("dia_semana"), str(h.get("hora_inicio") or "")[:5]) for h in pedidos
    }


# Os rótulos dos botões do template, menos o "Prefiro outro horário": botão de
# mensagem livre aceita só 20 caracteres.
ROTULOS_PROPOSTA = ("Pode ser", "Quero outro horário")


async def _enviar_proposta(
    numero: str,
    mensagem: dict,
    opcao: int | None,
    janela_aberta: bool,
    aproximado: bool = False,
    reescolha: bool = False,
    recado: str = "",
) -> tuple[dict, str, str]:
    """Manda uma proposta. Devolve (resposta da Meta, texto, tipo para o histórico).

    Com a janela de 24h aberta a conversa está em andamento: sai como mensagem
    com botões, sem o "Olá, Fulano!" do template, que no meio da conversa soa
    como robô começando de novo. Fora da janela só template sai (regra da Meta).
    Se a mensagem com botões for recusada, vai o template."""
    if janela_aberta:
        texto = texto_da_proposta(
            mensagem["variaveis"], opcao, saudacao=False, aproximado=aproximado,
            reescolha=reescolha, recado=recado, neuro=bool(mensagem.get("neuro")))
        botoes = list(zip(mensagem.get("botoes") or [], ROTULOS_PROPOSTA))
        if len(botoes) == len(ROTULOS_PROPOSTA):
            try:
                resposta = await whatsapp_client.enviar_botoes(numero, texto, botoes)
                return resposta, texto, "texto"
            except whatsapp_client.WhatsAppError as exc:
                logger.warning("Proposta com botões não saiu (%s); vai pelo template", exc)
    resposta = await whatsapp_client.enviar_template(
        numero, mensagem["template"], mensagem["variaveis"], botoes=mensagem["botoes"])
    return resposta, texto_da_proposta(
        mensagem["variaveis"], opcao, neuro=bool(mensagem.get("neuro"))), "template"


async def conversa_do_paciente(db: AsyncSession, paciente: dict) -> Conversa | None:
    """A conversa do paciente: pela ficha do Hamilton e, se não achar, pelo
    telefone (o Hamilton guarda sem DDI; o WhatsApp manda com 55)."""
    pid = paciente.get("id")
    if pid:
        achada = (
            await db.execute(select(Conversa).where(Conversa.paciente_hamilton_id == pid))
        ).scalars().first()
        if achada is not None:
            return achada
    telefone = hamilton_client.normalizar_telefone(paciente.get("telefone"))
    if not telefone:
        return None
    for conversa in (await db.execute(select(Conversa))).scalars().all():
        if hamilton_client.telefone_do_whatsapp(conversa.numero_whatsapp) == telefone:
            return conversa
    return None


# --- 1. Pedido ---------------------------------------------------------------

INSTRUCAO_CRITERIOS = """Você lê a conversa de uma pessoa que procura terapia na Allos e extrai o \
que ela pediu para escolhermos o terapeuta. Responda SÓ com um JSON, sem texto em volta:

{"modalidade": "online" | "presencial" | null,
 "abordagem_id": <número da lista abaixo> | null,
 "horarios": [{"dia_semana": 0-6, "hora_inicio": "HH:MM"}],
 "especialidade": "<tema ou público pedido, ex.: luto, ansiedade, criança>" | null,
 "genero_terapeuta": "mulher" | "homem" | null}

Regras:
- dia_semana: 0 = segunda ... 6 = domingo. Uma entrada por horário possível que a pessoa disse.
  "Terças e quintas à noite" vira terça 19:00 e quinta 19:00. Manhã = 09:00, tarde = 14:00,
  noite = 19:00 quando ela não disser a hora. Hora em múltiplos de 30 minutos.
- abordagem_id: só se ela pediu uma abordagem da lista. Nunca invente.
- genero_terapeuta: só se a pessoa disse que prefere (ou quer, ou se sente melhor com) uma
  terapeuta mulher ou um terapeuta homem. "Tanto faz", "sem preferência" ou nada dito = null.
- Use null (ou lista vazia) para o que ela não disse. Não deduza preferência que não foi dita.

Abordagens: {abordagens}
"""


def _validar_criterios(bruto: str | None, abordagens: dict[int, str]) -> dict:
    """JSON do modelo → critérios que o Hamilton aceita. O que não passar some."""
    if not bruto:
        return {}
    texto = bruto.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    try:
        dados = json.loads(texto)
    except json.JSONDecodeError:
        logger.warning("Extração de critérios devolveu JSON inválido")
        return {}
    if not isinstance(dados, dict):
        return {}
    criterios: dict = {}
    if dados.get("modalidade") in ("online", "presencial"):
        criterios["modalidade"] = dados["modalidade"]
    if isinstance(dados.get("abordagem_id"), int) and dados["abordagem_id"] in abordagens:
        criterios["abordagem_id"] = dados["abordagem_id"]
    horarios = []
    for h in dados.get("horarios") or []:
        if not isinstance(h, dict):
            continue
        dia, hora = h.get("dia_semana"), str(h.get("hora_inicio") or "")
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", hora)
        if isinstance(dia, int) and 0 <= dia <= 6 and m and int(m[1]) < 24 and m[2] in ("00", "30"):
            horarios.append({"dia_semana": dia, "hora_inicio": f"{int(m[1]):02d}:{m[2]}"})
    if horarios:
        criterios["horarios"] = horarios
    if isinstance(dados.get("especialidade"), str) and dados["especialidade"].strip():
        criterios["especialidade"] = dados["especialidade"].strip()[:200]
    if dados.get("genero_terapeuta") in GENEROS:
        criterios["genero_terapeuta"] = dados["genero_terapeuta"]
    return criterios


# Preferência de gênero do terapeuta, só quando a pessoa disse (Thainá,
# 02/12/2026: "não é pra perguntar, mas se a pessoa falar, precisa aparecer").
# Não filtra a lista: o Hamilton não tem o gênero do terapeuta. É só leitura,
# na etiqueta da fila e no aviso da tela de escolha.
GENEROS = {"mulher": "prefere terapeuta mulher", "homem": "prefere terapeuta homem"}


def _fala_original(conversa: Conversa) -> str:
    """O que o paciente disse sobre horário e preferência, como ele disse. A
    Thainá lê isto na tela quando a extração não pegar algo."""
    dados = conversa.dados_coletados or {}
    partes = [
        ("Horários", dados.get("horarios_disponiveis")),
        ("Preferência", dados.get("preferencia_terapeuta")),
        ("Motivo", dados.get("motivo_busca")),
        ("Observações", dados.get("observacoes")),
    ]
    return " | ".join(f"{rotulo}: {valor}" for rotulo, valor in partes if valor)[:1500]


async def extrair_criterios(db: AsyncSession, conversa: Conversa, abordagens: dict[int, str]) -> dict:
    """Critérios estruturados + a fala original. Se o modelo falhar, vai só a
    fala: o pedido entra na fila do mesmo jeito e a Thainá ajusta na tela."""
    criterios: dict = {}
    historico = await conversation.carregar_historico(db, conversa)
    transcricao = "\n".join(
        f"{'Pessoa' if m.get('role') == 'user' else 'Sofia'}: {m.get('content')}"
        for m in historico
        if m.get("role") in ("user", "assistant") and m.get("content")
    )
    contexto = "\n\n".join(p for p in (transcricao, _fala_original(conversa)) if p)
    if contexto.strip():
        lista = "; ".join(f"{pk} = {nome}" for pk, nome in sorted(abordagens.items()))
        try:
            resposta = await llm_client.get_llm_client().gerar_resposta(
                [{"role": "user", "content": contexto}],
                system_prompt=INSTRUCAO_CRITERIOS.replace("{abordagens}", lista or "(nenhuma)"),
            )
            criterios = _validar_criterios(resposta.texto, abordagens)
        except llm_client.LLMError:
            logger.warning("LLM falhou ao extrair critérios da conversa %s", conversa.id)
    criterios["texto_original"] = _fala_original(conversa)
    return criterios


async def _conversas_sem_pedido(db: AsyncSession, agora: datetime) -> list[Conversa]:
    candidatas = (
        await db.execute(
            select(Conversa)
            .where(Conversa.paciente_hamilton_id.is_not(None))
            .where(Conversa.eh_terapeuta.is_(False))
            .where(Conversa.cadastrado_em >= agora - JANELA_PEDIDO)
            .order_by(Conversa.cadastrado_em)
        )
    ).scalars().all()
    return [c for c in candidatas if CHAVE_PEDIDO not in (c.dados_coletados or {})][:PEDIDOS_POR_RODADA]


async def registrar_pedidos(db: AsyncSession, agora: datetime | None = None) -> dict:
    """Registra no Hamilton o pedido de quem foi cadastrado e ainda não tem.

    Fica na rodada do cron, e não no cadastro, por dois motivos: a extração é
    uma chamada a mais ao modelo, que somaria segundos à resposta que o
    paciente está esperando; e o que falhar aqui (Hamilton fora) é tentado de
    novo na rodada seguinte, sem ninguém precisar lembrar."""
    agora = agora or datetime.now(timezone.utc)
    conversas = await _conversas_sem_pedido(db, agora)
    if not conversas:
        return {"registrados": 0}
    cliente = hamilton_client.get_hamilton_client()
    try:
        abordagens = {
            a["pk_abordagem"]: a["abordagem"]
            for a in await cliente.listar_abordagens()
            if "pk_abordagem" in a and "abordagem" in a
        }
    except hamilton_client.HamiltonError as exc:
        logger.error("Encaminhamento: sem lista de abordagens, tenta na próxima rodada: %s", exc)
        return {"erro": "hamilton_indisponivel"}

    registrados = ignorados = 0
    for conversa in conversas:
        criterios = await extrair_criterios(db, conversa, abordagens)
        try:
            status, corpo = await cliente.registrar_pedido_encaminhamento(
                conversa.paciente_hamilton_id, criterios)
        except hamilton_client.HamiltonError as exc:
            logger.error("Pedido de encaminhamento da conversa %s não registrado: %s", conversa.id, exc)
            continue
        if status == 200:
            marca = (corpo.get("encaminhamento") or {}).get("id")
            registrados += 1
            nome = (conversa.dados_coletados or {}).get("nome_completo") or conversa.numero_whatsapp
            await escalation.alertar_equipe(db, nome, "encaminhamento: escolher terapeuta (aba Hoje)")
        else:
            # 409: já tem terapeuta (paciente antigo voltando); 404: ficha sumiu.
            marca = corpo.get("codigo") or f"http_{status}"
            ignorados += 1
        conversa.dados_coletados = {**(conversa.dados_coletados or {}), CHAVE_PEDIDO: marca}
        await db.commit()
    return {"registrados": registrados, "ignorados": ignorados}


# --- 1b. Envio à mão, pelo painel ---------------------------------------------
#
# Pedido da Thainá (27/11/2026). O pedido automático acima só pega quem foi
# cadastrado há menos de 14 dias e ainda não tem marca. Ficavam de fora dois
# grupos, e nenhum tinha caminho de volta:
#   - quem a equipe atendeu à mão (escalou, alguém resolveu na conversa) e nunca
#     foi cadastrado, ou foi há mais tempo;
#   - quem já passou pela fila e precisa voltar: recusou as propostas, o
#     terapeuta não aceitou, ou a conversa ficou marcada como ignorada.
# O Hamilton não precisou mudar: o pedido lá é idempotente (com um aberto,
# atualiza; com o anterior fechado, abre outro).

# O mínimo para existir ficha, o mesmo da tool `cadastrar_paciente`.
_PRECISA_PARA_CADASTRAR = (
    ("nome_completo", "o nome completo"),
    ("data_nascimento", "a data de nascimento"),
)


def _faltam_para_cadastrar(conversa: Conversa) -> list[str]:
    dados = conversa.dados_coletados or {}
    return [rotulo for campo, rotulo in _PRECISA_PARA_CADASTRAR if not dados.get(campo)]


async def enviar_manual(db: AsyncSession, conversa: Conversa) -> dict:
    """Põe (ou repõe) o paciente desta conversa na fila do encaminhamento.

    Cadastra no Hamilton se ainda não houver ficha, registra o pedido relendo a
    conversa e devolve a conversa à Sofia, que é quem responde à proposta de
    horário. Devolve `{"codigo": ...}` — a tela traduz, e nenhum texto vindo do
    Hamilton ou da conversa vai parar na URL.

    Nunca força: paciente que o Hamilton diz já ter terapeuta fica como está
    (trocar de terapeuta é feito lá), e a conversa não muda de mãos.
    """
    from app.services import cadastro, painel

    if conversa.eh_terapeuta:
        return {"codigo": "terapeuta"}
    cliente = hamilton_client.get_hamilton_client()
    try:
        if not (await cliente.fila_encaminhamentos()).get("ativo"):
            # O pedido seria aceito, mas não apareceria em tela nenhuma.
            return {"codigo": "desligado"}
        if conversa.paciente_hamilton_id is None:
            faltam = _faltam_para_cadastrar(conversa)
            if faltam:
                # O card só é preenchido com a conversa parada há 10 minutos. Quem
                # acabou de mandar os dados (Ariane, 17/12/2026: a pessoa respondeu
                # à coordenação e o botão foi apertado no minuto seguinte) seria
                # barrado com o nome escrito na tela. Relê a conversa agora.
                from app.services import anotacao

                try:
                    await anotacao.anotar(db, conversa, datetime.now(timezone.utc))
                except Exception:  # noqa: BLE001 — sem a releitura, só avisa o que falta
                    logger.warning("Releitura dos dados da conversa %s falhou", conversa.id)
                    await db.rollback()
                faltam = _faltam_para_cadastrar(conversa)
            if faltam:
                return {"codigo": "faltam_dados", "faltam": faltam}
            await cadastro.cadastrar_paciente(db, conversa)
            await db.commit()
            if conversa.paciente_hamilton_id is None:
                return {"codigo": "hamilton"}
        criterios = await extrair_criterios(db, conversa, await _mapa_abordagens(cliente))
        status, corpo = await cliente.registrar_pedido_encaminhamento(
            conversa.paciente_hamilton_id, criterios)
    except hamilton_client.HamiltonError as exc:
        logger.error("Envio manual ao encaminhamento da conversa %s falhou: %s", conversa.id, exc)
        return {"codigo": "hamilton"}

    enc = corpo.get("encaminhamento") or {}
    if status != 200:
        # 409: já tem terapeuta. 404: a ficha sumiu do Hamilton.
        codigo = "tem_terapeuta" if status == 409 else "sem_ficha"
        conversa.dados_coletados = {**(conversa.dados_coletados or {}), CHAVE_PEDIDO: codigo}
        await db.commit()
        return {"codigo": codigo}

    refeito = False
    em_aberto = {"aguardando_paciente": "paciente", "aguardando_terapeuta": "terapeuta"}
    if enc.get("status") in em_aberto and enc.get("id"):
        # Proposta mandada e ainda sem resposta (ex.: terapeuta errado, a pessoa
        # pediu outra coisa). Apertar o botão é a equipe refazendo a escolha
        # (Thainá, 02/12/2026): a proposta cai e a pessoa volta à fila. Até aqui
        # o Hamilton devolvia o pedido aberto e nada mudava, e a pessoa não
        # aparecia em Hoje. Nada é mandado ao paciente: se ele tocar no botão
        # velho, ouve que a proposta não vale mais e que vem outra.
        #
        # Já aceita pelo paciente, esperando o terapeuta (Taís, 02/12/2026:
        # respondeu "Funciona" e só depois disse que queria uma mulher): o
        # Hamilton não tem "cancelar", então a recusa é registrada no lado do
        # terapeuta, com o motivo dizendo que foi a equipe. Se ele tocar em
        # "Aceito" depois, ouve que o encaminhamento não está mais aberto.
        try:
            status, corpo = await cliente.responder_encaminhamento(
                int(enc["id"]), em_aberto[enc["status"]], False, MOTIVO_REFEITO)
        except hamilton_client.HamiltonError as exc:
            logger.error("Encaminhamento %s: não deu para refazer a proposta: %s", enc["id"], exc)
            return {"codigo": "hamilton"}
        if status != 200:
            return {"codigo": "em_andamento"}
        _marcar(conversa, CHAVE_PROPOSTA, None)
        _marcar(conversa, CHAVE_OPCOES, None)
        _marcar(conversa, CHAVE_RECUSA_SEM_MOTIVO, None)
        refeito = True
    conversa.dados_coletados = {**(conversa.dados_coletados or {}), CHAVE_PEDIDO: enc.get("id")}
    if conversa.modo == "humano":
        await painel.devolver_ao_bot(db, conversa)
    await db.commit()
    logger.info("Conversa %s enviada à mão ao encaminhamento", conversa.id)
    if refeito:
        return {"codigo": "refeito"}
    return {"codigo": "enviado" if enc.get("status", "pendente") == "pendente" else "em_andamento"}


MOTIVO_REFEITO = "Cancelado pela equipe, que refez a escolha pelo painel (não foi recusa de quem recebeu)."


# --- 2. Proposta ao paciente -------------------------------------------------

async def propor_ao_paciente(
    db: AsyncSession, enc: dict, reescolha: bool = False, recado: str = ""
) -> bool:
    """Depois da reserva: manda a proposta de horário ao paciente. Devolve se saiu.

    Fora da janela de 24h vai o template, com "Olá, Fulano!"; dentro, mensagem
    com botões sem a saudação (ver `_enviar_proposta`). Com duas opções saem
    duas mensagens, cada uma com os próprios botões. Se a 2ª não sair, a 1ª vale
    sozinha e a equipe é avisada."""
    from app.services import inicio_contato

    mensagens = enc.get("mensagens") or {}
    principal = mensagens.get("paciente")
    alternativa = mensagens.get("paciente_alternativa")
    paciente = enc.get("paciente") or {}
    if not principal:
        return False
    conversa = await conversa_do_paciente(db, paciente)
    numero = conversa.numero_whatsapp if conversa else None
    if not numero:
        # Brasileiro ganha o 55; estrangeiro (+DDI) perde o "+".
        numero = hamilton_client.para_wa_id(paciente.get("telefone"))
    if not numero:
        logger.error("Encaminhamento %s: paciente sem telefone; proposta não enviada", enc.get("id"))
        return False
    envios = [principal] + ([alternativa] if alternativa else [])
    duas = len(envios) == 2
    janela = conversa is not None and inicio_contato.janela_aberta(
        await inicio_contato.janela_ate(db, conversa))
    criterios = enc.get("criterios") or {}
    alt = enc.get("alternativa") or {}
    saiu = []
    for mensagem in envios:
        opcao = mensagem.get("opcao") or (1 if mensagem is principal else 2)
        if mensagem is principal:
            aproximado = horario_aproximado(criterios, enc.get("dia_semana"), enc.get("hora_inicio"))
        else:
            aproximado = horario_aproximado(criterios, alt.get("dia_semana"), alt.get("hora_inicio"))
        try:
            resposta, texto, tipo = await _enviar_proposta(
                numero, mensagem, opcao if duas else None, janela, aproximado, reescolha,
                recado if mensagem is principal else "")
        except whatsapp_client.WhatsAppError as exc:
            logger.error("Proposta do encaminhamento %s não saiu: %s", enc.get("id"), exc)
            if mensagem is principal:
                return False
            if conversa is not None:
                await _alertar_conversa(
                    db, conversa, "encaminhamento: a 2ª opção de horário NÃO saiu, avisar à mão")
            continue
        saiu.append(mensagem)
        if conversa is not None:
            await conversation.registrar_mensagem_enviada(
                db, conversa, texto, origem="bot", tipo=tipo,
                whatsapp_message_id=whatsapp_client.id_da_resposta(resposta))
    if conversa is not None:
        if enc.get("id"):
            _marcar(conversa, CHAVE_PROPOSTA, int(enc["id"]))
            _marcar(conversa, CHAVE_RECUSA_SEM_MOTIVO, None)
            _marcar(conversa, CHAVE_ESCOLHIDA, None)
            _marcar(conversa, CHAVE_OPCOES, _descricao_das_opcoes(saiu) if len(saiu) == 2 else None)
        if len(saiu) == 2:
            await _avisar_duas_opcoes(db, conversa)
        # Recado que não coube: a proposta saiu pelo template (janela fechada).
        if recado and principal in saiu and not janela:
            _marcar(conversa, CHAVE_RECADO, recado)
        else:
            _marcar(conversa, CHAVE_RECADO, None)
        await db.commit()
    return True


def recado_guardado(conversa: Conversa | None) -> bool:
    return bool(conversa and (conversa.dados_coletados or {}).get(CHAVE_RECADO))


async def entregar_recado_pendente(db: AsyncSession, conversa: Conversa) -> bool:
    """A pessoa escreveu (ou tocou num botão) e a janela abriu: sai o recado que
    a equipe deixou na proposta mandada pelo template. Uma vez só."""
    recado = (conversa.dados_coletados or {}).get(CHAVE_RECADO)
    if not recado:
        return False
    _marcar(conversa, CHAVE_RECADO, None)
    await db.commit()
    try:
        await conversation.enviar_texto_e_registrar(db, conversa, recado)
    except whatsapp_client.WhatsAppError as exc:
        logger.error("Recado da proposta da conversa %s não saiu: %s", conversa.id, exc)
        return False
    return True


def _descricao_das_opcoes(mensagens: list[dict]) -> dict[str, str]:
    saida = {}
    for indice, m in enumerate(mensagens, start=1):
        variaveis = list(m.get("variaveis") or []) + ["", "", ""]
        saida[str(m.get("opcao") or indice)] = f"{variaveis[1]}, {variaveis[2]}"
    return saida


async def _avisar_duas_opcoes(db: AsyncSession, conversa: Conversa) -> None:
    """Dentro da janela de 24h, uma linha dizendo que são duas e que é para
    escolher uma. Fora dela só template sai, e os dois já se explicam."""
    from app.services import inicio_contato

    if not inicio_contato.janela_aberta(await inicio_contato.janela_ate(db, conversa)):
        return
    try:
        resposta = await whatsapp_client.enviar_texto(conversa.numero_whatsapp, TEXTO_DUAS_OPCOES)
    except whatsapp_client.WhatsAppError as exc:
        logger.warning("Aviso de duas opções não saiu: %s", exc)
        return
    await conversation.registrar_mensagem_enviada(
        db, conversa, TEXTO_DUAS_OPCOES,
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta))


def opcoes_abertas(conversa: Conversa) -> dict[str, str]:
    """As duas propostas que ainda esperam resposta (vazio se é uma só)."""
    valor = (conversa.dados_coletados or {}).get(CHAVE_OPCOES)
    return dict(valor) if isinstance(valor, dict) else {}


# --- 3. Resposta do paciente -------------------------------------------------

async def _alertar_conversa(db: AsyncSession, conversa: Conversa, rotulo: str) -> None:
    nome = (conversa.dados_coletados or {}).get("nome_completo") or conversa.numero_whatsapp
    await escalation.alertar_equipe(db, nome, rotulo)


def texto_do_aviso_terapeuta(variaveis: list | None) -> str:
    """Como o aviso de encaminhamento aparece no painel (o corpo mora na Meta)."""
    partes = [str(v) for v in (variaveis or []) if str(v).strip()]
    return "\n".join(["[Aviso de encaminhamento]", *partes])


async def _registrar_aviso_terapeuta(db: AsyncSession, aviso: dict, resposta: dict) -> None:
    """Grava o aviso na conversa do terapeuta. Não derruba o fluxo do paciente."""
    from app.services import contato

    try:
        conversa = await contato.conversa_de_terapeuta(db, aviso["telefone"])
        await conversation.registrar_mensagem_enviada(
            db, conversa, texto=texto_do_aviso_terapeuta(aviso.get("variaveis")),
            tipo="template", whatsapp_message_id=whatsapp_client.id_da_resposta(resposta))
        await db.commit()
    except Exception:  # noqa: BLE001
        await db.rollback()
        logger.exception("Aviso de encaminhamento saiu mas não foi gravado no histórico")


def _marcar(conversa: Conversa, chave: str, valor) -> None:
    """Grava (ou tira, com `None`) uma marca em `dados_coletados`. Dict novo de
    propósito: mutar o JSON no lugar não é detectado pelo SQLAlchemy."""
    dados = dict(conversa.dados_coletados or {})
    if valor is None:
        dados.pop(chave, None)
    else:
        dados[chave] = valor
    conversa.dados_coletados = dados


def proposta_aberta(conversa: Conversa) -> int | None:
    """Id do encaminhamento cuja proposta espera resposta deste paciente."""
    valor = (conversa.dados_coletados or {}).get(CHAVE_PROPOSTA)
    return int(valor) if isinstance(valor, int) or str(valor or "").isdigit() else None


def recusa_sem_motivo(conversa: Conversa) -> int | None:
    """Id do encaminhamento recusado pelo paciente que ainda não disse o porquê."""
    valor = (conversa.dados_coletados or {}).get(CHAVE_RECUSA_SEM_MOTIVO)
    return int(valor) if isinstance(valor, int) or str(valor or "").isdigit() else None


async def tratar_botao_paciente(db: AsyncSession, conversa: Conversa, codigo: str, enc_id: int) -> str:
    """Toque do paciente na proposta. Devolve o texto a responder a ele (a
    janela de 24h foi aberta pelo toque, então vai como texto livre)."""
    _, texto = await _registrar_resposta_paciente(
        db, conversa, enc_id, codigo.startswith("prop_sim"), opcao=opcao_do_botao(codigo))
    return texto


async def responder_proposta_por_texto(
    db: AsyncSession, conversa: Conversa, aceitou: bool, motivo: str = "", opcao=None
) -> dict:
    """A resposta ESCRITA à proposta, pela ferramenta `responder_proposta`.

    Mesmo efeito do toque no botão. Devolve o resultado para o modelo escrever a
    fala final: ele não pode inventar o que aconteceu no Hamilton."""
    enc_id = proposta_aberta(conversa)
    if enc_id is None:
        return {"status": "sem_proposta_aberta",
                "orientacao": "Não há proposta de horário esperando resposta. Siga a conversa normalmente."}
    abertas = opcoes_abertas(conversa)
    # Com uma proposta só (ou uma só sobrando), o número não importa.
    if len(abertas) < 2 or opcao not in (1, 2) or isinstance(opcao, bool):
        opcao = None
    if aceitou and opcao is None and len(abertas) >= 2:
        return {"status": "escolher_opcao", "opcoes": abertas,
                "orientacao": "Há duas opções e não ficou claro qual ela quer. Pergunte qual "
                              "das duas, dizendo terapeuta e horário de cada."}
    situacao, texto = await _registrar_resposta_paciente(
        db, conversa, enc_id, aceitou, (motivo or "").strip(), opcao=opcao)
    orientacao = {
        "recusa_registrada": (
            "A recusa foi registrada e a equipe já foi avisada para procurar outro horário. "
            "NÃO escale e NÃO diga que vai chamar a coordenadora: o próximo passo é a nova proposta. "
            + ("" if (motivo or "").strip() else
               "Pergunte, numa frase, o que não funcionou nessa proposta (o dia, o horário, outra coisa).")
        ),
        "aceite_registrado": (
            "O aceite foi registrado e o terapeuta foi avisado. Responda com este texto, sem "
            f"falar de coordenadora: \"{TEXTO_PACIENTE_SIM}\""
        ),
        "proposta_vencida": "Essa proposta não vale mais. Diga que a equipe vai mandar uma nova em breve.",
        "opcao_descartada": (
            "Só essa opção saiu; a outra continua reservada. Pergunte se a outra serve. "
            "NÃO escale."),
        "opcao_fechada": "Essa opção já tinha saído; a outra continua valendo. Pergunte se ela serve.",
        "escolher_opcao": "Pergunte qual das duas opções ela prefere, dizendo terapeuta e horário de cada.",
        "ja_escolheu": "Ela já tinha escolhido a outra opção, e é essa que vale. Diga isso numa frase.",
        "erro": "Não deu para registrar agora. Diga que recebeu e que a equipe confirma por aqui.",
    }[situacao]
    resultado = {"status": situacao, "texto_de_referencia": texto, "orientacao": orientacao}
    if situacao in ("escolher_opcao", "opcao_descartada", "opcao_fechada"):
        resultado["opcoes"] = opcoes_abertas(conversa)
    return resultado


async def registrar_motivo_recusa_paciente(db: AsyncSession, conversa: Conversa, motivo: str) -> dict:
    """O porquê de uma recusa do paciente, escrito depois dela (ferramenta
    `registrar_motivo_recusa`). Vai para a fila da triagem, junto da recusa."""
    enc_id = recusa_sem_motivo(conversa)
    motivo = (motivo or "").strip()
    if enc_id is None or not motivo:
        return {"status": "nada_a_registrar"}
    _marcar(conversa, CHAVE_RECUSA_SEM_MOTIVO, None)
    try:
        status, _ = await hamilton_client.get_hamilton_client().motivo_encaminhamento(enc_id, motivo)
    except hamilton_client.HamiltonError as exc:
        logger.error("Motivo da recusa do encaminhamento %s não registrado: %s", enc_id, exc)
        return {"status": "erro"}
    return {"status": "motivo_registrado" if status == 200 else "nada_a_registrar",
            "orientacao": "Agradeça em uma frase e diga que a nova proposta chega por aqui."}


async def _registrar_resposta_paciente(
    db: AsyncSession, conversa: Conversa, enc_id: int, aceitou: bool, motivo: str = "",
    opcao: int | None = None,
) -> tuple[str, str]:
    """Botão ou texto, o mesmo caminho: registra no Hamilton e devolve
    `(situação, texto para o paciente)`. `opcao` é o número da proposta (1 ou
    2) quando a equipe mandou duas."""
    cliente = hamilton_client.get_hamilton_client()
    try:
        status, corpo = await cliente.responder_encaminhamento(
            enc_id, "paciente", aceitou, motivo, opcao=opcao)
    except hamilton_client.HamiltonError as exc:
        logger.error("Resposta do paciente ao encaminhamento %s não registrada: %s", enc_id, exc)
        await _alertar_conversa(db, conversa, "encaminhamento: resposta do paciente não registrada, conferir")
        return "erro", "Recebi! Nossa equipe vai confirmar e te responde por aqui."
    aberta = proposta_aberta(conversa) == enc_id
    if status == 409 and corpo.get("codigo") == "opcao":
        return "escolher_opcao", TEXTO_QUAL_OPCAO
    restantes = opcoes_abertas(conversa)
    if status == 409 and aberta and restantes and str(opcao) not in restantes:
        # A outra opção continua esperando: esta é que já tinha saído.
        return "opcao_fechada", TEXTO_OPCAO_FECHADA
    enc = corpo.get("encaminhamento") or {}
    if status == 200 and not aceitou and enc.get("status") == "aguardando_paciente":
        # Recusou uma das duas; a outra segue reservada esperando resposta.
        restantes.pop(str(opcao), None)
        _marcar(conversa, CHAVE_OPCOES, restantes or None)
        return "opcao_descartada", TEXTO_OPCAO_DESCARTADA
    # Respondida (ou vencida/já respondida): a proposta não espera mais nada.
    if aberta:
        _marcar(conversa, CHAVE_PROPOSTA, None)
        _marcar(conversa, CHAVE_OPCOES, None)
    if status != 200:
        escolhida = (conversa.dados_coletados or {}).get(CHAVE_ESCOLHIDA) or {}
        if (opcao is not None and escolhida.get("enc") == enc_id
                and escolhida.get("opcao") not in (None, opcao)):
            return "ja_escolheu", TEXTO_JA_ESCOLHEU
        return "proposta_vencida", TEXTO_PROPOSTA_VENCIDA
    if aceitou and opcao is not None:
        _marcar(conversa, CHAVE_ESCOLHIDA, {"enc": enc_id, "opcao": opcao})

    enc = corpo.get("encaminhamento") or {}
    if not aceitou:
        if not motivo:
            _marcar(conversa, CHAVE_RECUSA_SEM_MOTIVO, enc_id)
        await _alertar_conversa(db, conversa, "encaminhamento: paciente pediu outro horário (aba Hoje)")
        return "recusa_registrada", TEXTO_PACIENTE_NAO

    await _avisar_terapeuta(db, conversa, enc, enc_id)
    return "aceite_registrado", TEXTO_PACIENTE_SIM


async def _avisar_terapeuta(db: AsyncSession, conversa: Conversa | None, enc: dict, enc_id) -> bool:
    """Manda ao terapeuta o template com "Aceito"/"Não aceito". Devolve se saiu."""
    aviso = (enc.get("mensagens") or {}).get("terapeuta")
    enviado = False
    if aviso and aviso.get("telefone"):
        try:
            resposta_aviso = await whatsapp_client.enviar_template(
                aviso["telefone"], aviso["template"], aviso["variaveis"], botoes=aviso["botoes"])
            enviado = True
            await _registrar_aviso_terapeuta(db, aviso, resposta_aviso)
        except whatsapp_client.WhatsAppError as exc:
            logger.error("Aviso ao terapeuta do encaminhamento %s não saiu: %s", enc_id, exc)
    if not enviado and conversa is not None:
        # Sem o aviso o terapeuta nunca responde, e a reserva só cairia no prazo.
        await _alertar_conversa(db, conversa, "encaminhamento: aviso ao terapeuta NÃO saiu, avisar à mão")
    return enviado


async def mandar_so_ao_terapeuta(db: AsyncSession, enc: dict) -> bool:
    """O paciente já combinou o horário com a equipe (Thainá, 01/12/2026).

    Caso de uso: o terapeuta não respondeu a tempo, a reserva venceu e a
    equipe acertou outro horário com o paciente por fora. Mandar a proposta de
    novo ao paciente seria a terceira mensagem igual. Então a reserva recém
    feita recebe o "sim" do paciente aqui mesmo (a mesma chamada do botão
    "Pode ser"), e o Hamilton devolve o aviso do terapeuta, que sai na hora.
    Daí em diante é o fluxo de sempre: o "Aceito" do terapeuta grava o vínculo
    e o paciente recebe a confirmação com o horário novo.
    """
    enc_id = enc.get("id")
    if not enc_id:
        return False
    cliente = hamilton_client.get_hamilton_client()
    try:
        status, corpo = await cliente.responder_encaminhamento(int(enc_id), "paciente", True)
    except hamilton_client.HamiltonError as exc:
        logger.error("Encaminhamento %s: sim do paciente não registrado: %s", enc_id, exc)
        return False
    if status != 200:
        logger.error("Encaminhamento %s: sim do paciente recusado (%s)", enc_id, status)
        return False
    atualizado = corpo.get("encaminhamento") or {}
    conversa = await conversa_do_paciente(db, atualizado.get("paciente") or enc.get("paciente") or {})
    return await _avisar_terapeuta(db, conversa, atualizado, enc_id)


# --- 4. Resposta do terapeuta ------------------------------------------------

def _e_parceria(enc: dict, conversa: Conversa) -> bool:
    """Paciente de parceria não paga mensalidade. Vale o que o Hamilton diz no
    aviso ao terapeuta (valor 0,00) ou a marca do cadastro pela Sofia."""
    variaveis = ((enc.get("mensagens") or {}).get("terapeuta") or {}).get("variaveis") or []
    valor = str(variaveis[5]) if len(variaveis) > 5 else ""
    return valor == "0,00" or bool((conversa.dados_coletados or {}).get("is_parceria"))


async def _avisar_paciente_confirmado(enc: dict) -> None:
    """Conta ao paciente que deu certo. Texto livre: costuma estar dentro da
    janela aberta pelo toque dele em "Pode ser"; se não estiver, a Meta recusa
    e fica no log (o terapeuta vai procurá-lo de qualquer jeito)."""
    msg_paciente = (enc.get("mensagens") or {}).get("paciente") or {}
    variaveis = msg_paciente.get("variaveis") or []
    if len(variaveis) < 3:
        return
    async with async_session() as db:
        conversa = await conversa_do_paciente(db, enc.get("paciente") or {})
        if conversa is None:
            return
        # Quem é o terapeuta fica guardado aqui: o aviso de pagamento pendente
        # precisa dele, e o Hamilton não o informa à Sofia (03/12/2026).
        from app.services import pesquisa, sem_pagamento

        sem_pagamento.guardar_terapeuta(conversa, enc.get("terapeuta"))
        # Neuro não recebe cobrança de mensalidade nem pesquisa de terapia. O
        # False também conta: quem veio pela neuro e começou terapia é cobrado.
        neuro = bool(msg_paciente.get("neuro"))
        _marcar(conversa, pesquisa.CHAVE_ATENDIMENTO_NEURO, neuro)
        await db.commit()
        texto = texto_paciente_confirmado(
            variaveis[1], variaveis[2], _e_parceria(enc, conversa),
            neuro=neuro)
        try:
            resposta = await whatsapp_client.enviar_texto(conversa.numero_whatsapp, texto)
        except whatsapp_client.WhatsAppError as exc:
            logger.warning("Confirmação ao paciente do encaminhamento %s não saiu: %s", enc.get("id"), exc)
            return
        wamid = ((resposta or {}).get("messages") or [{}])[0].get("id")
        await conversation.registrar_mensagem_enviada(db, conversa, texto, whatsapp_message_id=wamid)
        await db.commit()


async def _alertar(nome: str, rotulo: str) -> None:
    async with async_session() as db:
        await escalation.alertar_equipe(db, nome, rotulo)


async def tratar_botao_terapeuta(
    db: AsyncSession, conversa: Conversa, wamid: str | None, codigo: str, enc_id: int
) -> None:
    """Toque do terapeuta no aviso de encaminhamento.

    Vale mesmo com a conversa em modo humano: o toque é o que grava o vínculo
    no Hamilton (ação de negócio, não conversa). As respostas ficam gravadas na
    conversa do terapeuta.
    """
    numero = conversa.numero_whatsapp

    async def _responder(texto: str, sigiloso: bool = False) -> None:
        await conversation.enviar_texto_e_registrar(db, conversa, texto, sigiloso=sigiloso)

    if wamid:
        await whatsapp_client.marcar_como_lida(wamid)
    if _ja_visto(wamid):
        return
    aceitou = codigo == "enc_aceito"
    cliente = hamilton_client.get_hamilton_client()
    try:
        status, corpo = await cliente.responder_encaminhamento(enc_id, "terapeuta", aceitou)
    except hamilton_client.HamiltonError as exc:
        logger.error("Resposta do terapeuta %s ao encaminhamento %s falhou: %s",
                     mascarar_telefone(numero), enc_id, exc)
        _wamids_vistos.pop(wamid or "", None)  # deixa tocar de novo: não foi culpa dele
        await _responder("Não consegui registrar agora. Tente tocar de novo em alguns minutos.")
        return

    enc = corpo.get("encaminhamento") or {}
    nome_paciente = (enc.get("paciente") or {}).get("nome") or "Paciente"
    if status == 409 and corpo.get("codigo") == "slot_tomado":
        await _responder(TEXTO_SLOT_TOMADO)
        await _alertar(nome_paciente, "encaminhamento: horário ocupado antes do aceite, escolher de novo")
        return
    if status != 200:
        await _responder(TEXTO_ENCAMINHAMENTO_FECHADO)
        return

    msg_paciente = (enc.get("mensagens") or {}).get("paciente") or {}
    variaveis = msg_paciente.get("variaveis") or ["", "", ""]
    if aceitou:
        texto_aceito = TEXTO_NEURO_ACEITO if msg_paciente.get("neuro") else TEXTO_TERAPEUTA_ACEITO
        await _responder(
            texto_aceito.format(paciente=nome_paciente, quando=variaveis[2]),
            sigiloso=True)
        await _avisar_paciente_confirmado(enc)
        logger.info("Encaminhamento %s aceito pelo terapeuta; vínculo gravado no Hamilton", enc_id)
        return
    _aguardando_motivo[numero] = (enc_id, time.monotonic())
    await _responder(TEXTO_TERAPEUTA_RECUSOU)
    await _alertar(nome_paciente, "encaminhamento: terapeuta recusou, escolher outro (aba Hoje)")


async def capturar_motivo(db: AsyncSession, conversa: Conversa, texto: str | None) -> bool:
    """Se este terapeuta acabou de recusar, o texto dele é o motivo. Devolve se
    tratou (senão, quem chama segue com a resposta fixa de sempre)."""
    numero = conversa.numero_whatsapp
    pendente = _aguardando_motivo.get(numero)
    if not pendente or not (texto or "").strip():
        return False
    enc_id, quando = pendente
    if time.monotonic() - quando > _TEMPO_PARA_MOTIVO:
        _aguardando_motivo.pop(numero, None)
        return False
    _aguardando_motivo.pop(numero, None)
    try:
        await hamilton_client.get_hamilton_client().motivo_encaminhamento(enc_id, texto.strip())
    except hamilton_client.HamiltonError as exc:
        logger.error("Motivo do encaminhamento %s não gravado: %s", enc_id, exc)
    resposta = TEXTO_MOTIVO_HORARIO if await _motivo_de_horario(texto) else TEXTO_MOTIVO_OBRIGADO
    await conversation.enviar_texto_e_registrar(db, conversa, resposta)
    return True


async def _motivo_de_horario(texto: str) -> bool:
    """A IA lê o motivo e diz se é de horário. Qualquer falha vira "não":
    sai o agradecimento de sempre e nada trava."""
    try:
        resposta = await llm_client.get_llm_client().gerar_resposta(
            [{"role": "user", "content": texto.strip()[:500]}],
            system_prompt=INSTRUCAO_MOTIVO_HORARIO,
        )
    except Exception:  # noqa: BLE001 — o agradecimento sai do mesmo jeito
        logger.warning("Não deu para classificar o motivo da recusa; vai o agradecimento")
        return False
    return (resposta.texto or "").strip().upper().startswith("SIM")


# --- Rodada do cron ----------------------------------------------------------

async def rodar(db: AsyncSession) -> dict:
    """Solta as reservas vencidas e registra os pedidos novos. Com a trava do
    Hamilton desligada, não faz nada."""
    cliente = hamilton_client.get_hamilton_client()
    try:
        expiracao = await cliente.expirar_encaminhamentos()
    except hamilton_client.HamiltonError as exc:
        logger.error("Encaminhamento: Hamilton fora, tenta na próxima rodada: %s", exc)
        return {"erro": "hamilton_indisponivel"}
    if not expiracao.get("ativo"):
        return {"ativo": False}
    for enc in expiracao.get("expirados") or []:
        nome = (enc.get("paciente") or {}).get("nome") or "Paciente"
        await escalation.alertar_equipe(db, nome, "encaminhamento sem resposta no prazo, escolher de novo")
    return {
        "ativo": True,
        "expirados": len(expiracao.get("expirados") or []),
        **await registrar_pedidos(db),
    }


# --- Painel: a tela em que a Thainá escolhe ----------------------------------

DIAS_CURTOS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
DIAS_LONGOS = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]


def hora_legivel(hhmm: str | None) -> str:
    """'19:00' → '19h'; '18:30' → '18h30'."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", hhmm or "")
    if not m:
        return hhmm or ""
    return f"{int(m[1])}h" if m[2] == "00" else f"{int(m[1])}h{m[2]}"


def proxima_data(dia_semana: int, hoje=None):
    """Próxima data (a partir de amanhã) no dia da semana — a mesma regra do
    Hamilton para a 1ª sessão, para o campo já vir preenchido certo."""
    from datetime import date as _date
    dia = (hoje or _date.today()) + timedelta(days=1)
    return dia + timedelta(days=(dia_semana - dia.weekday()) % 7)


def etiquetas(criterios: dict, abordagens: dict[int, str] | None = None) -> list[dict]:
    """O pedido em etiquetas curtas para a fila. `filtra` diz se o critério
    entra no match ou é só leitura (especialidade, enquanto não há cadastro)."""
    abordagens = abordagens or {}
    saida = []
    if criterios.get("modalidade"):
        saida.append({"texto": criterios["modalidade"], "filtra": True})
    if criterios.get("abordagem_id"):
        nome = abordagens.get(criterios["abordagem_id"], f"abordagem {criterios['abordagem_id']}")
        saida.append({"texto": nome, "filtra": True})
    horarios = criterios.get("horarios") or []
    if horarios:
        saida.append({"texto": ", ".join(
            f"{DIAS_CURTOS[h['dia_semana']]} {hora_legivel(h['hora_inicio'])}" for h in horarios[:4]
        ) + (" …" if len(horarios) > 4 else ""), "filtra": True})
    if criterios.get("genero_terapeuta") in GENEROS:
        saida.append({"texto": GENEROS[criterios["genero_terapeuta"]], "filtra": False,
                      "destaque": True,
                      "dica": "Dito pela pessoa na conversa. Não filtra a lista."})
    if criterios.get("especialidade"):
        saida.append({"texto": criterios["especialidade"], "filtra": False,
                      "dica": "Não filtra: os terapeutas ainda não têm especialidade cadastrada"})
    return saida


def _quando(iso: str | None):
    if not iso:
        return None
    try:
        valor = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


async def _mapa_abordagens(cliente) -> dict[int, str]:
    try:
        return {a["pk_abordagem"]: a["abordagem"] for a in await cliente.listar_abordagens()
                if "pk_abordagem" in a}
    except hamilton_client.HamiltonError:
        return {}


_ERRO_FILA = "Não consegui buscar os encaminhamentos no Hamilton agora."


async def fila_para_painel(cliente=None, db: AsyncSession | None = None) -> dict:
    """A fila do Hamilton pronta para a tela. **Nunca levanta**: qualquer defeito
    vira `erro`, e a aba Hoje — a home do painel — segue de pé com o resto.

    O `except Exception` é de propósito: não é só o Hamilton fora (`HamiltonError`).
    Uma resposta 200 com formato inesperado também derrubava a home inteira com 500,
    e esta fila é o pedaço menos importante da tela."""
    cliente = cliente or hamilton_client.get_hamilton_client()
    try:
        return await _fila_para_painel(cliente, db)
    except Exception as exc:  # noqa: BLE001 — ver docstring
        logger.error("Fila de encaminhamento indisponível: %s", exc, exc_info=True)
        return {"ativo": None, "itens": [], "erro": _ERRO_FILA}


async def _fila_para_painel(cliente, db: AsyncSession | None = None) -> dict:
    fila = await cliente.fila_encaminhamentos()
    if not fila.get("ativo"):
        return {"ativo": False, "itens": [], "erro": None}
    itens_brutos = list(fila.get("itens") or [])
    abordagens = await _mapa_abordagens(cliente) if any(
        (i.get("criterios") or {}).get("abordagem_id") for i in itens_brutos) else {}
    itens = []
    for i in itens_brutos:
        enc, paciente, recusa = i.get("encaminhamento") or {}, i.get("paciente") or {}, i.get("ultima_recusa")
        # A conversa, para o botão "Abrir conversa" ao lado de "Escolher
        # terapeuta" (Thainá, 02/12/2026): sem ele era ir em Conversas e buscar.
        conversa = await conversa_do_paciente(db, paciente) if db is not None else None
        itens.append({
            "id": enc.get("id"),
            "conversa_id": conversa.id if conversa else None,
            "nome": paciente.get("nome") or "Paciente",
            "telefone": paciente.get("telefone"),
            "etiquetas": etiquetas(i.get("criterios") or {}, abordagens),
            "quando": _quando(enc.get("created_at")),
            "recusa": {
                "status": recusa.get("status_label"),
                "terapeuta": (recusa.get("terapeuta") or {}).get("nome"),
                "motivo": recusa.get("motivo_recusa"),
            } if recusa else None,
        })
    return {"ativo": True, "itens": itens, "erro": None}


async def item_da_fila(enc_id: int, cliente=None) -> dict | None:
    """O item bruto da fila (paciente, encaminhamento, critérios, recusa)."""
    cliente = cliente or hamilton_client.get_hamilton_client()
    fila = await cliente.fila_encaminhamentos()
    for i in fila.get("itens") or []:
        if (i.get("encaminhamento") or {}).get("id") == enc_id:
            return i
    return None


def criterios_do_formulario(modalidade: str, abordagem_id: str, dias: list[str],
                            horas: list[str], anteriores: dict) -> dict:
    """O que a Thainá ajustou na tela, no formato do Hamilton. Especialidade e
    fala original vêm do pedido: ela não edita, só lê."""
    criterios = {
        k: anteriores[k]
        for k in ("especialidade", "texto_original", "genero_terapeuta")
        if anteriores.get(k)
    }
    if modalidade in ("online", "presencial"):
        criterios["modalidade"] = modalidade
    if abordagem_id.isdigit():
        criterios["abordagem_id"] = int(abordagem_id)
    horarios = []
    for dia, hora in zip(dias, horas):
        if dia.isdigit() and 0 <= int(dia) <= 6 and re.fullmatch(r"\d{2}:\d{2}", hora or ""):
            horarios.append({"dia_semana": int(dia), "hora_inicio": hora})
    if horarios:
        criterios["horarios"] = horarios
    return criterios


def _intervalos(de_ferias: list[dict]) -> list[tuple]:
    from datetime import date as _date

    saida = []
    for f in de_ferias or []:
        try:
            saida.append((_date.fromisoformat(f["inicio"]), _date.fromisoformat(f["fim"])))
        except (KeyError, TypeError, ValueError):
            continue
    return saida


def em_ferias(dia, de_ferias: list[dict]) -> bool:
    """O dia cai dentro de um pedido de férias pendente ou aprovado."""
    return any(inicio <= dia <= fim for inicio, fim in _intervalos(de_ferias))


def depois_das_ferias(dia, de_ferias: list[dict]):
    """A mesma data, ou a primeira do mesmo dia da semana depois das férias.

    Férias bloqueiam o encaminhamento no período (Thainá, 02/12/2026): a 1ª
    sessão não pode cair nelas. Vale para pedido pendente e aprovado.
    """
    for _ in range(60):  # teto: férias de mais de um ano não existem
        if not em_ferias(dia, de_ferias):
            return dia
        dia = dia + timedelta(days=7)
    return dia


def carga(candidato: dict) -> str | None:
    """"7 de 10 pacientes", ou None se o Hamilton não mandou a contagem.

    `pacientes_ativos`/`pacientes_max` vêm da lista de candidatos do Hamilton
    (30/11/2026). Sem máximo cadastrado, mostra só quantos ele atende."""
    ativos, maximo = candidato.get("pacientes_ativos"), candidato.get("pacientes_max")
    if not isinstance(ativos, int):
        return None
    if isinstance(maximo, int) and maximo > 0:
        return f"{ativos} de {maximo} pacientes"
    return f"{ativos} {'paciente' if ativos == 1 else 'pacientes'} (sem máximo cadastrado)"


def preparar_candidatos(
    candidatos: list[dict], hoje=None, ferias: dict[int, list[dict]] | None = None
) -> list[dict]:
    """Candidatos do Hamilton com rótulos de horário, horas livres em português
    (vírgula decimal) e a data sugerida para a 1ª sessão de cada slot.

    `ferias`: pedidos de férias por id de terapeuta (`ferias.por_terapeuta`),
    para a Thainá ver antes de mandar o paciente para quem vai se ausentar."""
    ferias = ferias or {}
    saida = []
    for c in candidatos:
        de_ferias = ferias.get((c.get("terapeuta") or {}).get("id")) or []
        slots = []
        for s in c.get("slots") or []:
            proxima = proxima_data(s["dia_semana"], hoje)
            depois = depois_das_ferias(proxima, de_ferias)
            slots.append({
                **s,
                "rotulo": f"{DIAS_CURTOS[s['dia_semana']]} {hora_legivel(s['hora_inicio'])}",
                "rotulo_longo": f"{DIAS_LONGOS[s['dia_semana']]}, {hora_legivel(s['hora_inicio'])}",
                "exato": s.get("distancia") == 0,
                "proxima": depois.isoformat(),
                "depois_das_ferias": depois != proxima,
            })
        horas = c.get("horas_livres") or 0
        saida.append({
            **c,
            "slots": slots,
            "horas": f"{horas:.1f}".replace(".", ","),
            "carga": carga(c),
            "ferias": ferias.get((c.get("terapeuta") or {}).get("id")) or [],
        })
    return saida
