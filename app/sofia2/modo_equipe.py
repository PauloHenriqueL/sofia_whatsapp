"""Modo equipe da terapia (`prompts/equipe.md`; contratos, Modo equipe): respostas às
pendências, data da primeira sessão, pedido de férias e chamados para a coordenadora.

Cada pendência aberta para quem escreve é um item de `estado.pendencias`, posto por quem
manda a mensagem que a abre, num formato só:
`{"id": <PendenciaEquipe no Hamilton>, "tipo": paciente_novo | paciente_novo_sem_resposta |
confirmacao_primeira_sessao | mensalidade_em_aberto, "quem": "terapeuta" | "supervisor" |
"coordenacao", "paciente": <primeiro nome>, "paciente_id", "conversa_id": <conversa do
paciente>}`, mais `"sessao"` (ISO) na confirmação e `"cobranca"` (id no Asaas) na mensalidade.

Este módulo é o tratador único das respostas: o toque chega pelo webhook com o payload
`pend:<id>:<botão>` (`tocar`), a resposta escrita pelo modelo (`como_botao`), e os dois
seguem o mesmo caminho; a confirmação da primeira sessão é de `confirmacao.py`. Também é o
único cliente das rotas `/sofia2/pendencias/` (abrir, fechar, liberar).

Nenhum chamado deste modo passa a conversa: as ferramentas avisam a coordenadora aqui
mesmo (`_avisar`) e devolvem só a nota ao modelo, porque `Efeito.chamar_coordenadora`
passa a conversa no turno. O aviso fora das 9h–21h (menos `risco`) espera em
`_alertas_adiados`, que o relógio envia (`enviar_alertas_adiados`).

O aviso de paciente novo (`equipe.paciente_novo`) sai daqui, pedido pela marcação
(`horario.py`) e pelo relógio (`avisar_paciente_novo`), que também manda o
`equipe.paciente_novo_sem_resposta` 24 h depois, se a pendência continua aberta.
"""

from datetime import date, datetime, timedelta, timezone

from app.models import Conversa
from app.services import config_negocio, contato, conversation, escalation, ferias, inicio_contato, tools, whatsapp_client
from app.services.hamilton_client import HamiltonClient, HamiltonError, para_wa_id, telefone_do_whatsapp
from app.sofia2 import acompanhamento, confirmacao, coordenadora, relogio
from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.horario import DIAS_EXTENSO
from app.sofia2.relogio import FUSO
from app.sofia2.textos import textos

ORIGEM = "modo_equipe"
COORDENACAO = "coordenacao"
PACIENTE_NOVO = "paciente_novo"
SEM_RESPOSTA = "paciente_novo_sem_resposta"
CONFIRMACAO = confirmacao.PENDENCIA
MENSALIDADE = "mensalidade_em_aberto"
# Tipo -> (texto que abriu a pendência, de onde vêm os botões; o que ela pede).
TIPOS = {
    PACIENTE_NOVO: ("equipe.paciente_novo", "aviso de paciente novo"),
    SEM_RESPOSTA: (
        "equipe.paciente_novo_sem_resposta",
        "paciente novo sem resposta do terapeuta",
    ),
    CONFIRMACAO: ("pos_sessao.confirmacao", "confirmação da primeira sessão"),
    MENSALIDADE: ("mensalidade.em_aberto", "mensalidade em aberto"),
}
VOU_CHAMAR, NAO_POSSO, VOU_VER = "Vou chamar", "Não posso atender", "Vou ver"
CIENTE, JA_PAGO = "Tô ciente", "Já foi pago"
PREFIXO_PAYLOAD = "pend"
PRAZO_JA_FOI_PAGO = timedelta(days=7)
# Depois de [Vou chamar] a pendência fecha, e a data combinada ainda pode chegar por aqui.
SEM_DATA = "_pacientes_sem_data"
ADIADOS = "_alertas_adiados"
TAMANHO_RESOLUCAO = 255  # `PendenciaEquipe.resolucao` no Hamilton
_PENDENCIAS = "/api/v1/sofia2/pendencias/"


# --------------------------------------------------------------------------- #
# Cliente das rotas de pendências do Hamilton (A e D importam daqui)


async def _post(cliente: HamiltonClient, rota: str, corpo: dict) -> dict:
    resp = await cliente._request("POST", rota, json=corpo)
    if resp.status_code not in (200, 201):
        raise HamiltonError(f"POST {rota} falhou ({resp.status_code})")
    return resp.json()


async def abrir_pendencia(cliente: HamiltonClient, corpo: dict) -> dict:
    """`corpo` como o `PendenciaSerializer` do Hamilton (chave, tipo, descricao, quem,
    dat_prazo e, opcionais, terapeuta e paciente). Abrir de novo com a mesma chave
    devolve a que já existe. Devolve o JSON do Hamilton, com `pendencia_id`."""
    return await _post(cliente, _PENDENCIAS, corpo)


async def fechar_pendencia(
    cliente: HamiltonClient, pendencia_id: int, resolucao: str
) -> bool:
    """Fecha; True se já estava fechada (vale o primeiro fechamento)."""
    resolucao = coordenadora.uma_linha(resolucao, TAMANHO_RESOLUCAO)
    corpo = await _post(
        cliente, f"{_PENDENCIAS}{pendencia_id}/fechar/", {"resolucao": resolucao}
    )
    return bool(corpo.get("ja_estava_fechada"))


async def liberar_pendencia(cliente: HamiltonClient, pendencia_id: int) -> None:
    """Libera o horário do paciente com o terapeuta da pendência e fecha as dele."""
    await _post(cliente, f"{_PENDENCIAS}{pendencia_id}/liberar/", {})


def payload(pendencia_id: int, botao: str) -> str:
    """O id do botão que acompanha a mensagem que abre a pendência."""
    return f"{PREFIXO_PAYLOAD}:{pendencia_id}:{botao}"


async def fora_do_teste(session, numero: str, paciente: str) -> bool:
    """Só os celulares de `numeros_sofia2` recebem mensagens à equipe da Sofia-2; os outros
    ficam de fora, com um alerta à coordenação. Quem abre pendência pergunta antes de abrir."""
    if contato.na_lista(numero, "numeros_sofia2"):
        return False
    await escalation.alertar_equipe(
        session, paciente, "destinatário fora do teste: a mensagem à equipe não saiu"
    )
    return True


async def entregar_pendencia(session, numero: str, item: dict) -> Conversa | None:
    """Põe o item no estado de quem recebe a pendência (conversa criada se não existir);
    None para número fora do teste. Quem recebe pendência responde no modo equipe, menos
    a conversa que está num fluxo de venda ou de paciente, que continua nele."""
    if await fora_do_teste(session, numero, item["paciente"]):
        return None
    conversa = await conversation.obter_ou_criar_conversa(session, numero)
    equipe = await est.obter_ou_criar(session, conversa.id)
    if equipe.fluxo is None:
        equipe.modo = "equipe"
    equipe.pendencias = [*equipe.pendencias, item]
    return conversa


async def enviar_a_equipe(
    session, conversa: Conversa, nome_texto: str, modelo: str, valores: dict,
    pendencia_id: int, agora: datetime, texto: str | None = None,
) -> None:
    """Depois do commit: com a janela aberta, o texto com os botões; senão, o modelo da
    Meta. Os botões levam `pend:<id>:<botão>`. `texto`: versão do texto fixo já pronta."""
    from app.routers import webhook  # o webhook importa este módulo: no topo, import circular

    fixo = textos()[nome_texto]
    (texto,) = (texto,) if texto else fixo.renderizar(valores)
    ids = [payload(pendencia_id, b) for b in fixo.botoes]
    if inicio_contato.janela_aberta(await inicio_contato.janela_ate(session, conversa), agora):
        await webhook._enviar_em_bolhas(
            session, conversa, conversa.numero_whatsapp, texto, botoes=list(zip(ids, fixo.botoes, strict=True))
        )
        return
    resposta = await whatsapp_client.enviar_template(
        conversa.numero_whatsapp,
        modelo,
        [coordenadora.uma_linha(str(v)) for v in valores.values()],
        botoes=ids,
    )
    await conversation.registrar_mensagem_enviada(
        session, conversa, texto, tipo="template",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
    )


# --------------------------------------------------------------------------- #
# Apoio


def _falas(nome: str, valores: dict | None = None) -> list[tuple[str, None]]:
    return [(b, None) for b in textos()[nome].renderizar(valores)]


def _quando(valor: datetime) -> str:
    valor = valor.astimezone(FUSO)
    hora = f"{valor.hour}h{valor.minute:02d}" if valor.minute else f"{valor.hour}h"
    return f"{DIAS_EXTENSO[valor.weekday()]}, {valor:%d/%m}, às {hora}"


def _data_hora(valor) -> datetime | None:
    """Data e hora futuras, em São Paulo quando vêm sem fuso; senão None."""
    try:
        quando = datetime.fromisoformat(str(valor or "").strip())
    except ValueError:
        return None
    quando = quando if quando.tzinfo else quando.replace(tzinfo=FUSO)
    return quando if quando > relogio.agora() else None


async def _quem(ctx: Contexto) -> dict:
    """`{terapeuta_id, nome}` de quem escreve, lido do Hamilton uma vez por conversa;
    vazio com o Hamilton fora ou número que ele não reconhece."""
    if "_equipe" not in ctx.estado.campos_fluxo:
        try:
            achado = await ctx.hamilton.terapeuta_por_telefone(
                ctx.conversa.numero_whatsapp
            )
        except HamiltonError:
            return {}
        achado = achado or {}
        quem = {"terapeuta_id": achado.get("terapeuta_id"), "nome": achado.get("nome")}
        est.registrar_campos(ctx.estado, _equipe=quem)
        partes = (quem["nome"] or "").split()
        ctx.estado.nome = ctx.estado.nome or (partes[0] if partes else None)
    return ctx.estado.campos_fluxo["_equipe"]


async def _avisar(
    ctx: Contexto, motivo: str, trecho: str | None = None, quem: str | None = None
) -> None:
    """Chamado que só avisa. `quem` é de quem a frase fala (o paciente, em alguns motivos).
    Fora do horário de envio, o aviso espera o relógio."""
    await _quem(ctx)
    saida = await coordenadora.chamar_coordenadora(
        ctx.session, ctx.estado, motivo, trecho
    )
    await alertar_ou_adiar(ctx, motivo, saida, quem or saida.quem)


async def alertar_ou_adiar(ctx: Contexto, motivo: str, saida, quem: str) -> None:
    """O alerta de um chamado que só avisa; fora das 9h–21h (menos `risco`) ele espera em
    `_alertas_adiados`, que `enviar_alertas_adiados` manda. O turno usa o mesmo."""
    if relogio.pode_enviar(motivo):
        await escalation.alertar_equipe(ctx.session, quem, saida.motivo)
        return
    adiado = {"quem": quem, "motivo": saida.motivo, "em": saida.enviar_em.isoformat()}
    est.registrar_campos(
        ctx.estado, **{ADIADOS: [*ctx.estado.campos_fluxo.get(ADIADOS, []), adiado]}
    )


async def enviar_alertas_adiados(ctx: Contexto, ate, momento: datetime) -> list | None:
    """Passo do relógio: envia os avisos à coordenadora que venceram; [] quando enviou."""
    adiados = ctx.estado.campos_fluxo.get(ADIADOS) or []
    vencidos = [a for a in adiados if datetime.fromisoformat(a["em"]) <= momento]
    if not vencidos:
        return None
    est.registrar_campos(
        ctx.estado, **{ADIADOS: [a for a in adiados if a not in vencidos]}
    )
    for alerta in vencidos:
        await escalation.alertar_equipe(ctx.session, alerta["quem"], alerta["motivo"])
    return []


async def _evento(ctx: Contexto, p: dict, acao: str, **dados) -> None:
    await est.registrar_evento(
        ctx.session,
        ctx.estado.conversa_id,
        ORIGEM,
        ctx.estado.fluxo,
        ctx.estado.etapa,
        {
            "acao": acao,
            "pendencia": p["id"],
            "tipo": p["tipo"],
            "paciente_id": p.get("paciente_id"),
            **dados,
        },
    )


async def _fechar(ctx: Contexto, p: dict, resolucao: str, acao: str) -> bool:
    """Fecha no Hamilton e tira a pendência do estado de todos que a receberam. False
    se ela já estava fechada: o que a resposta dispara, quem fechou já disparou."""
    ja_estava = await fechar_pendencia(ctx.hamilton, p["id"], resolucao)
    await confirmacao.fechar_pendencias(ctx.session, p["id"])
    await _evento(ctx, p, acao, ja_estava_fechada=ja_estava)
    return not ja_estava


async def _falhou(ctx: Contexto, paciente: str) -> Efeito:
    await _avisar(
        ctx, "outro", f"a resposta sobre {paciente} não foi registrada no Hamilton"
    )
    return Efeito(
        nota_ao_modelo="O Hamilton não respondeu e nada foi registrado; a coordenadora foi "
        "avisada. Diga isso em uma frase."
    )


def _pendencia(ctx: Contexto, pendencia_id) -> dict | None:
    return next((p for p in ctx.estado.pendencias if p.get("id") == pendencia_id), None)


_JA_RESOLVIDA = Efeito(
    nota_ao_modelo="Essa pendência já estava resolvida (por outra pessoa ou pelo pagamento); "
    "nada foi registrado. Diga isso em uma frase."
)
_NAO_ACHEI = Efeito(
    nota_ao_modelo="Nada registrado: essa não é uma pendência aberta para quem escreve. "
    "Se não estiver claro de que paciente a pessoa fala, pergunte."
)


# --------------------------------------------------------------------------- #
# Os toques (e a resposta escrita que vale como eles)


async def _vou_chamar(ctx: Contexto, p: dict) -> Efeito:
    if not await _fechar(ctx, p, "Vou chamar", "vou_chamar"):
        return _JA_RESOLVIDA
    sem_data = [
        x
        for x in ctx.estado.campos_fluxo.get(SEM_DATA, [])
        if x["paciente_id"] != p["paciente_id"]
    ]
    est.registrar_campos(
        ctx.estado,
        **{
            SEM_DATA: [
                *sem_data,
                {
                    "paciente_id": p["paciente_id"],
                    "paciente": p["paciente"],
                    "conversa_id": p.get("conversa_id"),
                },
            ]
        },
    )
    return Efeito(falas=_falas("equipe.vou_chamar", {"paciente": p["paciente"]}))


async def _nao_posso(ctx: Contexto, p: dict) -> Efeito:
    # O Hamilton libera o horário e fecha as pendências do terapeuta sobre o paciente.
    await liberar_pendencia(ctx.hamilton, p["id"])
    await confirmacao.fechar_pendencias(ctx.session, p["id"])
    await _evento(ctx, p, "nao_posso_atender")
    await _avisar(ctx, "terapeuta_nao_pode", quem=p["paciente"])
    return Efeito(falas=_falas("equipe.nao_posso_atender"))


async def _ja_pago(ctx: Contexto, p: dict) -> Efeito:
    await abrir_pendencia(
        ctx.hamilton,
        {
            "chave": f"mensalidade_ja_foi_pago:{p['cobranca']}",
            "tipo": "mensalidade_ja_foi_pago",
            "descricao": f"Conferir no Asaas e no banco a mensalidade de {p['paciente']}, que a equipe disse que já foi paga",
            "quem": COORDENACAO,
            "paciente": p["paciente_id"],
            "dat_prazo": (relogio.agora() + PRAZO_JA_FOI_PAGO).isoformat(),
        },
    )
    await _evento(ctx, p, "ja_foi_pago")
    if p.get("quem") == COORDENACAO:
        return Efeito(falas=_falas("mensalidade.ja_foi_pago_coordenadora"))
    return Efeito(falas=_falas("mensalidade.ja_foi_pago"))


def _so_texto(nome: str):
    """Toque que só responde: a pendência segue aberta, com os prazos dela."""

    async def responder(ctx: Contexto, p: dict) -> Efeito:
        return Efeito(falas=_falas(nome))

    return responder


NO_TOQUE = {
    VOU_CHAMAR: _vou_chamar,
    NAO_POSSO: _nao_posso,
    VOU_VER: _so_texto("equipe.vou_ver"),
    CIENTE: _so_texto("mensalidade.to_ciente"),
    JA_PAGO: _ja_pago,
}
# Os da confirmação (`pos_sessao.confirmacao`) são tratados em `confirmacao.py`.
BOTOES = [*NO_TOQUE, "Aconteceu", "Não aconteceu", "Foi remarcada"]


async def responder_botao(ctx: Contexto, pendencia_id, botao: str) -> Efeito:
    """O caminho único do toque e da resposta escrita que vale como ele."""
    p = _pendencia(ctx, pendencia_id)
    if p is None:
        return _NAO_ACHEI
    if botao not in textos()[TIPOS[p["tipo"]][0]].botoes:
        return Efeito(
            nota_ao_modelo=f"Nada registrado: [{botao}] não é botão dessa pendência."
        )
    if p["tipo"] == CONFIRMACAO:
        return await confirmacao.responder(ctx, p, botao)
    try:
        return await NO_TOQUE[botao](ctx, p)
    except HamiltonError:
        return await _falhou(ctx, p["paciente"])


async def tocar(ctx: Contexto, payload_do_botao: str) -> Efeito | None:
    """O webhook chama com o payload do botão; None se não é `pend:<id>:<botão>`."""
    prefixo, _, resto = payload_do_botao.partition(":")
    pendencia_id, _, botao = resto.partition(":")
    if prefixo != PREFIXO_PAYLOAD or not pendencia_id.isdigit():
        return None
    return await responder_botao(ctx, int(pendencia_id), botao)


async def como_botao(ctx: Contexto, argumentos: dict) -> Efeito:
    return await responder_botao(
        ctx, argumentos.get("pendencia"), str(argumentos.get("botao"))
    )


# --------------------------------------------------------------------------- #
# Data da primeira sessão, outras pendências, férias e outros assuntos


async def registrar_primeira_sessao(ctx: Contexto, argumentos: dict) -> Efeito:
    paciente_id = argumentos.get("paciente_id")
    abertas = [
        p
        for p in ctx.estado.pendencias
        if p.get("paciente_id") == paciente_id
        and p.get("tipo") in (PACIENTE_NOVO, SEM_RESPOSTA)
    ]
    sem_data = ctx.estado.campos_fluxo.get(SEM_DATA, [])
    achado = next(
        (x for x in [*abertas, *sem_data] if x["paciente_id"] == paciente_id), None
    )
    if achado is None:
        return _NAO_ACHEI
    paciente = achado["paciente"]
    quando = _data_hora(argumentos.get("data_hora"))
    if quando is None:
        return Efeito(
            nota_ao_modelo="Nada registrado: a data e a hora não vieram legíveis ou já passaram. "
            "Peça o dia e o horário que ficaram combinados."
        )
    try:
        await _post(
            ctx.hamilton,
            f"/api/v1/sofia2/pacientes/{paciente_id}/primeira-sessao/",
            {"dat_primeira_sessao": quando.isoformat()},
        )
        for p in abertas:
            await _fechar(
                ctx,
                p,
                f"Primeira sessão combinada: {_quando(quando)}.",
                "data_primeira_sessao",
            )
    except HamiltonError:
        return await _falhou(ctx, paciente)
    est.registrar_campos(
        ctx.estado,
        **{SEM_DATA: [x for x in sem_data if x["paciente_id"] != paciente_id]},
    )
    if conversa_id := achado.get("conversa_id"):
        confirmacao.mudar_sessao(
            await est.obter_ou_criar(ctx.session, conversa_id), quando
        )
    return Efeito(
        nota_ao_modelo=f"Registrado no Hamilton: primeira sessão de {paciente} {_quando(quando)}. "
        "Agradeça em uma frase."
    )


async def resolver_pendencia(ctx: Contexto, argumentos: dict) -> Efeito:
    p = _pendencia(ctx, argumentos.get("pendencia"))
    if p is None:
        return _NAO_ACHEI
    resumo = est.sem_cpf(
        coordenadora.uma_linha(str(argumentos.get("resumo") or ""), TAMANHO_RESOLUCAO)
    )
    if not argumentos.get("fecha"):
        ctx.estado.pendencias = [
            {**x, "combinado": resumo} if x is p else x for x in ctx.estado.pendencias
        ]
        await _evento(ctx, p, "combinado")
        return Efeito(
            nota_ao_modelo="Registrado; a pendência continua aberta (a da mensalidade fecha "
            "sozinha quando o pagamento cai). Responda em uma frase."
        )
    try:
        if not await _fechar(ctx, p, resumo or "Resolvida.", "resolvida"):
            return _JA_RESOLVIDA
    except HamiltonError:
        return await _falhou(ctx, p["paciente"])
    return Efeito(
        nota_ao_modelo="Pendência fechada no Hamilton. Responda em uma frase."
    )


async def registrar_pedido_ferias(ctx: Contexto, argumentos: dict) -> Efeito:
    """Como hoje (`services/ferias.py`), que também avisa a coordenação. `ferias.registrar`
    faz commit no meio do turno: é o pedido de hoje reusado sem mudança, e o que já estava
    no estado até aqui vai junto, sem dano."""
    desde = datetime.now(timezone.utc) - ferias.JANELA_HISTORICO
    historico = await conversation.carregar_historico(
        ctx.session, ctx.conversa, desde=desde
    )
    resultado = await ferias.registrar(
        ctx.session,
        ctx.conversa,
        argumentos,
        await _quem(ctx),
        ferias.dias_escritos(historico),
    )
    if resultado["status"] == "invalido":
        return Efeito(
            nota_ao_modelo=f"Pedido não registrado: {resultado['motivo']} Pergunte só o que faltou."
        )
    return Efeito(
        nota_ao_modelo=f"Pedido {resultado['status']}: {resultado['periodo']}. Diga que a "
        "coordenação vai conferir e dar um parecer, que vem por aqui. Não prometa aprovação "
        "nem prazo."
    )


async def chamar_coordenadora(ctx: Contexto, argumentos: dict) -> Efeito:
    await _avisar(
        ctx, argumentos["motivo"], str(argumentos.get("resumo") or "sem resumo")
    )
    return Efeito(
        nota_ao_modelo="A coordenadora foi avisada e responde por aqui. Diga isso em uma "
        "frase, sem prometer prazo."
    )


# --------------------------------------------------------------------------- #
# O que o modelo recebe


def _linha(p: dict) -> str:
    linha = f"- pendência {p['id']}: {TIPOS[p['tipo']][1]} de {p['paciente']}"
    if p.get("sessao"):
        linha += f", marcada para {_quando(datetime.fromisoformat(p['sessao']))}"
    linha += f" (você responde como {p['quem']})"
    if p.get("combinado"):
        linha += f"; já registrado: {p['combinado']}"
    return linha


async def contexto(ctx: Contexto) -> str:
    """Quem escreve, a data de hoje, as pendências abertas, os pacientes novos ainda sem
    a data da primeira sessão e os pedidos de férias (`prompts/equipe.md`, O que você recebe)."""
    hoje = relogio.agora()
    quem = await _quem(ctx)
    pedidos = await ferias.pedidos_da_conversa(ctx.session, ctx.conversa.id)
    sem_data = ctx.estado.campos_fluxo.get(SEM_DATA, [])
    partes = [
        f"Quem escreve: {quem.get('nome') or 'alguém da equipe'}.",
        f"Hoje: {DIAS_EXTENSO[hoje.weekday()]}, {hoje:%d/%m/%Y}.",
        "Pendências abertas:\n"
        + ("\n".join(_linha(p) for p in ctx.estado.pendencias) or "Nenhuma."),
        "Pacientes novos sem a data da primeira sessão:\n"
        + (
            "\n".join(
                f"- {x['paciente']} (paciente_id {x['paciente_id']})" for x in sem_data
            )
            or "Nenhum."
        ),
        f"Pedidos de férias:\n{ferias._descrever_pedidos(pedidos, hoje.date())}",
    ]
    return "## Quem escreve e o que está aberto\n\n" + "\n\n".join(partes)


# --------------------------------------------------------------------------- #
# As ferramentas (`confirmar_sessao` é de `confirmacao.FERRAMENTAS_EQUIPE`)

FERRAMENTAS = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "A resposta escrita equivale a um botão da pendência: faz o que o toque faria.",
            {
                "pendencia": {
                    "type": "integer",
                    "description": "o número da pendência, como no contexto",
                },
                "botao": {"type": "string", "enum": BOTOES},
            },
            ("pendencia", "botao"),
        ),
        como_botao,
    ),
    "registrar_primeira_sessao": Ferramenta(
        schema(
            "registrar_primeira_sessao",
            "O dia e o horário da primeira sessão que o terapeuta combinou com o paciente novo.",
            {
                "paciente_id": {"type": "integer"},
                "data_hora": {
                    "type": "string",
                    "description": "AAAA-MM-DDTHH:MM, como a pessoa escreveu",
                },
            },
            ("paciente_id", "data_hora"),
        ),
        registrar_primeira_sessao,
    ),
    "resolver_pendencia": Ferramenta(
        schema(
            "resolver_pendencia",
            "Uma linha do que ficou combinado ou resolvido, e se a pendência fecha.",
            {
                "pendencia": {
                    "type": "integer",
                    "description": "o número da pendência, como no contexto",
                },
                "resumo": {"type": "string"},
                "fecha": {"type": "boolean"},
            },
            ("pendencia", "resumo", "fecha"),
        ),
        resolver_pendencia,
    ),
    tools.REGISTRAR_PEDIDO_FERIAS: Ferramenta(
        next(
            t
            for t in tools.TOOLS_TERAPEUTA
            if t["function"]["name"] == tools.REGISTRAR_PEDIDO_FERIAS
        ),
        registrar_pedido_ferias,
    ),
    # Substitui a geral: no modo equipe só estes motivos, e o chamado não passa a conversa.
    "chamar_coordenadora": Ferramenta(
        schema(
            "chamar_coordenadora",
            "Passa um assunto para a coordenadora da clínica, que responde por aqui; `risco` "
            "quando alguém da equipe conta que um paciente está em risco.",
            {
                "motivo": {"type": "string", "enum": ["outro", "risco"]},
                "resumo": {
                    "type": "string",
                    "description": "uma linha, inicial minúscula",
                },
            },
            ("motivo", "resumo"),
        ),
        chamar_coordenadora,
    ),
}



# --------------------------------------------------------------------------- #
# Aviso de paciente novo (terapia, Etapa 11; textos 12; relógios, Aviso de paciente novo)

AVISO = "_paciente_novo"  # na conversa do paciente, até o aviso sem resposta sair ou cair


def prazo_paciente_novo() -> timedelta:
    return timedelta(hours=config_negocio.valor("prazo_paciente_novo_horas"))


_TRECHO_PAGO = " e já pagou a primeira mensalidade"


def marcar_aviso(estado, marcacao: dict, sexo: str | None) -> None:
    """Chamado pela marcação (venda ou troca): o aviso sai no próximo `avisar_paciente_novo`."""
    est.registrar_campos(estado, **{AVISO: {"marcacao": marcacao, "sexo": sexo}})


def _dia(primeira: date) -> str:
    dia = DIAS_EXTENSO[primeira.weekday()].removesuffix("-feira")
    return f"{'no' if primeira.weekday() >= 5 else 'na'} {dia}, dia {primeira.day}"


def _hora(hora_inicio: str) -> str:
    h, m = hora_inicio.split(":")[:2]
    return f"{int(h)}h" if m == "00" else f"{int(h)}h{m}"


def _quem_chamar(ctx: Contexto, paciente: str) -> tuple[str, str]:
    """(quem o terapeuta chama, telefone): o paciente ou, quando quem marcou fica com a
    conversa (menor de idade ou "fala comigo"), o responsável."""
    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    numero = telefone_do_whatsapp(ctx.conversa.numero_whatsapp)
    if estado.para_quem != "outra":
        return paciente, numero
    if campos.get("quem_chama") == "paciente":
        return paciente, campos["whatsapp_paciente"]
    return f"{estado.nome}, responsável por {paciente}", numero


async def _avisar_terapeuta(ctx: Contexto, aviso: dict, agora: datetime) -> None:
    """Abre a pendência, põe o item no estado do terapeuta, faz commit e só então envia.
    Com o pagamento em conferência, e na troca, sai sem o trecho do pagamento."""
    campos, marcacao = ctx.estado.campos_fluxo, aviso["marcacao"]
    paciente = acompanhamento.primeiro_nome(campos.get("nome_completo") or ctx.estado.nome)
    contatos = await confirmacao.contatos_do_terapeuta(ctx.hamilton, marcacao["terapeuta_id"])
    numero = para_wa_id((contatos.get("terapeuta") or {}).get("whatsapp"))
    if numero is None:
        est.registrar_campos(ctx.estado, **{AVISO: None})
        await escalation.alertar_equipe(
            ctx.session, paciente, "o terapeuta escolhido não tem WhatsApp no Hamilton: avise-o do paciente novo"
        )
        return
    if await fora_do_teste(ctx.session, numero, paciente):
        est.registrar_campos(ctx.estado, **{AVISO: None})
        return
    primeira = date.fromisoformat(marcacao["dat_primeira_sessao"])
    resposta = await abrir_pendencia(
        ctx.hamilton,
        {
            "chave": f"paciente_novo:{marcacao['paciente_id']}:{marcacao['terapeuta_id']}:{primeira}",
            "tipo": PACIENTE_NOVO,
            "descricao": f"Chamar {paciente}, paciente novo, para combinar a primeira sessão",
            "quem": "terapeuta",
            "terapeuta": marcacao["terapeuta_id"],
            "paciente": marcacao["paciente_id"],
            "dat_prazo": (agora + prazo_paciente_novo()).isoformat(),
        },
    )
    pendencia_id = resposta["pendencia_id"]
    conversa = await entregar_pendencia(
        ctx.session,
        numero,
        {
            "id": pendencia_id, "tipo": PACIENTE_NOVO, "quem": "terapeuta", "paciente": paciente,
            "paciente_id": marcacao["paciente_id"], "conversa_id": ctx.estado.conversa_id,
        },
    )
    est.registrar_campos(
        ctx.estado,
        **{AVISO: {**aviso, "pendencia_id": pendencia_id, "conversa_terapeuta": conversa.id,
                   "terapeuta": acompanhamento.primeiro_nome(contatos["terapeuta"]["nome"]), "enviado_em": agora.isoformat()}},
    )
    await ctx.session.commit()
    quem_chamar, telefone = _quem_chamar(ctx, paciente)
    valores = {
        "nome": acompanhamento.primeiro_nome(contatos["terapeuta"]["nome"]),
        "Paciente": paciente,
        "quarta-feira": DIAS_EXTENSO[primeira.weekday()],
        "15h": _hora(marcacao["hora_inicio"]),
        "na quarta, dia 16": _dia(primeira),
        "quem chamar": quem_chamar,
        "telefone": telefone,
    }
    (texto,) = textos()["equipe.paciente_novo"].renderizar(valores)
    pago = campos.get("pagamento") == "confirmado" and not campos.get("_terapeuta_anterior")
    try:
        await enviar_a_equipe(
            ctx.session, conversa, "equipe.paciente_novo",
            "paciente_novo" if pago else "paciente_novo_sem_pagamento",
            valores, pendencia_id, agora, texto if pago else texto.replace(_TRECHO_PAGO, ""),
        )
    except whatsapp_client.WhatsAppError:
        await escalation.alertar_equipe(ctx.session, paciente, "o aviso de paciente novo não saiu para o terapeuta")


def _ontem(enviado: datetime, agora: datetime) -> str:
    """"Ontem" no dia seguinte ao aviso; se a janela das 9h às 21h empurrou o envio, o dia do aviso."""
    if (agora.date() - enviado.date()).days == 1:
        return "Ontem"
    dia = DIAS_EXTENSO[enviado.weekday()]
    return f"{'No' if enviado.weekday() >= 5 else 'Na'} {dia}"


async def _avisar_sem_resposta(ctx: Contexto, aviso: dict, agora: datetime) -> None:
    """Para a coordenação e o supervisor, juntos, com a mesma pendência."""
    marcacao = aviso["marcacao"]
    contatos = await confirmacao.contatos_do_terapeuta(ctx.hamilton, marcacao["terapeuta_id"])
    paciente = acompanhamento.primeiro_nome(
        ctx.estado.campos_fluxo.get("nome_completo") or ctx.estado.nome
    )
    terapeuta = aviso["terapeuta"]
    ele = {"F": "ela", "M": "ele"}.get(aviso.get("sexo"), terapeuta)
    primeira = date.fromisoformat(marcacao["dat_primeira_sessao"])
    destino = [(contatos.get("supervisor"), "supervisor"), *((c, COORDENACAO) for c in contatos.get("coordenacao") or [])]
    envios, vistos = [], set()
    for pessoa, quem in destino:
        numero = para_wa_id((pessoa or {}).get("whatsapp"))
        if numero is None or numero in vistos:
            continue
        vistos.add(numero)
        conversa = await entregar_pendencia(
            ctx.session,
            numero,
            {
                "id": aviso["pendencia_id"], "tipo": SEM_RESPOSTA, "quem": quem, "paciente": paciente,
                "paciente_id": marcacao["paciente_id"], "conversa_id": ctx.estado.conversa_id,
            },
        )
        if conversa is None:
            continue
        envios.append((conversa, {
            "nome": acompanhamento.primeiro_nome(pessoa["nome"]),
            "Ontem": _ontem(datetime.fromisoformat(aviso["enviado_em"]), agora),
            "terapeuta": terapeuta,
            "paciente": paciente,
            "para quarta, dia 16, às 15h": f"para {_dia(primeira).split(' ', 1)[1]}, às {_hora(marcacao['hora_inicio'])}",
            "ele": ele,
        }))
    est.registrar_campos(ctx.estado, **{AVISO: None})
    await ctx.session.commit()
    for conversa, valores in envios:
        try:
            await enviar_a_equipe(
                ctx.session, conversa, "equipe.paciente_novo_sem_resposta", SEM_RESPOSTA,
                valores, aviso["pendencia_id"], agora,
            )
        except whatsapp_client.WhatsAppError:
            await escalation.alertar_equipe(ctx.session, paciente, "o aviso de paciente novo sem resposta não saiu")


async def _ainda_aberta(session, aviso: dict) -> bool:
    terapeuta = await est.obter_ou_criar(session, aviso["conversa_terapeuta"])
    return any(p.get("id") == aviso["pendencia_id"] for p in terapeuta.pendencias)


async def avisar_paciente_novo(ctx: Contexto, ate, agora: datetime) -> list | None:
    """Passo do relógio na conversa do paciente (e chamado logo depois da marcação): o aviso
    ao terapeuta e, 24 h depois sem toque, o aviso sem resposta; só das 9h às 21h. Hamilton
    fora: tenta de novo na volta seguinte. [] quando agiu."""
    aviso = ctx.estado.campos_fluxo.get(AVISO)
    if not aviso or not relogio.pode_enviar(quando=agora):
        return None
    try:
        if not aviso.get("enviado_em"):
            await _avisar_terapeuta(ctx, aviso, agora)
            return []
        if agora < datetime.fromisoformat(aviso["enviado_em"]) + prazo_paciente_novo():
            return None
        if not await _ainda_aberta(ctx.session, aviso):
            est.registrar_campos(ctx.estado, **{AVISO: None})
            return []
        await _avisar_sem_resposta(ctx, aviso, agora)
    except HamiltonError:
        return None
    return []
