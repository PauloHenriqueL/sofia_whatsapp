"""Modo paciente da terapia: quem já está em atendimento, da primeira sessão em diante
(contratos.md, "Modo paciente"; especificação da terapia, seção 4; `prompts/paciente.md`).

A Sofia resolve o prático (troca de terapeuta, segunda via, forma de pagar, conferência,
valor e vencimento); o resto, devolução inclusive, vai à coordenadora pela ferramenta geral
`chamar_coordenadora` (`pedido_humano`, `devolucao` ou `outro`).

Etapas do fluxo terapia (`ETAPAS`):
    paciente: o prompt do modo paciente
    forma_pagamento: a pergunta da forma aberta; quem lê é o prompt de pagamento, dados e horário
    troca_horario: a escolha do novo horário numa troca, lida pelo mesmo prompt. Nada muda no
        Hamilton até a marcação nova: desistir volta para onde ela estava.
Campos em `estado.campos_fluxo`, além dos da venda:
    o_que_quer_diferente: o que ela quer diferente na próxima pessoa (só na Sofia)
    _terapeuta_anterior: quem atendia antes da troca (fica fora da nova lista)
    _troca_depois_da_primeira_sessao, _etapa_antes_da_troca: para onde a troca volta
    _reconferir_mensalidade_em: iso; quem roda o relógio chama `reconferir_mensalidade`
"""

from datetime import date, timedelta
from decimal import Decimal

from app.services.hamilton_client import HamiltonError
from app.sofia2 import estado as est
from app.sofia2 import horario, pagamento_dados, relogio
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.escolha import CLINICA_ALLOS, CLINICA_ESCOLA
from app.sofia2.identificacao_descoberta import OUTRA, SI, _pedir_disponibilidade
from app.sofia2.relogio import MESES
from app.sofia2.textos import textos

PROMPT = "terapia/paciente"
PROMPT_PAGAMENTO_DADOS_HORARIO = "terapia/pagamento-dados-horario"
RECONFERENCIA = timedelta(minutes=15)
# O inverso de `cobranca_hamilton`: o Hamilton guarda "allos"/"escola" e "cheia"/"200"/"150".
_CLINICA = {"allos": CLINICA_ALLOS, "escola": CLINICA_ESCOLA}
_FAIXA = {"cheia": None, "200": 200, "150": 150}

# Portas do Hamilton (o id é o do paciente).
_MENSALIDADE = "/api/v1/cobranca/pacientes/{}/mensalidade/"
_FORMA = "/api/v1/cobranca/pacientes/{}/forma/"
_TROCA = "/api/v1/sofia2/pacientes/{}/troca/"
_NAO_APARECE = (
    "pagamento_nao_aparece",
    "disse que pagou, e o pagamento não aparece no Asaas",
)


def _paciente_id(estado) -> int | None:
    """O paciente da venda desta conversa ou, se não houve, a única ficha em atendimento."""
    if paciente_id := estado.campos_fluxo.get("paciente_hamilton_id"):
        return paciente_id
    em_atendimento = [f["id"] for f in estado.fichas if f.get("em_atendimento")]
    return em_atendimento[0] if len(em_atendimento) == 1 else None


async def _hamilton(
    ctx: Contexto, pedido: str, metodo: str, rota: str, **kwargs
) -> dict | Efeito:
    """O corpo da resposta 200, ou o chamado da coordenadora com `pedido` no resumo."""
    paciente_id = _paciente_id(ctx.estado)
    if paciente_id is None:
        return Efeito(
            chamar_coordenadora=(
                "outro",
                f"{pedido}, e não deu para saber qual é a ficha no Hamilton",
            )
        )
    try:
        resp = await ctx.hamilton._request(metodo, rota.format(paciente_id), **kwargs)
    except HamiltonError:
        resp = None
    if resp is None or resp.status_code != 200:
        return Efeito(
            chamar_coordenadora=(
                "outro",
                f"{pedido}, e o Hamilton não respondeu como esperado",
            )
        )
    return resp.json()


def _reais(valor: str) -> str:
    return f"{Decimal(valor):.2f}".replace(".", ",").removesuffix(",00")


def _em_dia(mensalidade: dict) -> bool:
    cobranca = mensalidade["cobranca"]
    return not cobranca or cobranca["pago"]


async def enviar_segunda_via(ctx: Contexto, argumentos: dict) -> Efeito:
    mensalidade = await _hamilton(
        ctx, "pediu o link da mensalidade", "GET", _MENSALIDADE
    )
    if isinstance(mensalidade, Efeito):
        return mensalidade
    if _em_dia(mensalidade):
        return Efeito(
            nota_ao_modelo="Não há mensalidade em aberto: está tudo pago. Diga isso em uma frase."
        )
    cobranca = mensalidade["cobranca"]
    mes = MESES[date.fromisoformat(cobranca["vencimento"]).month - 1]
    (texto,) = textos()["paciente.segunda_via"].renderizar(
        {"mês": mes, "link": cobranca["link"]}
    )
    return Efeito(falas=[(texto, None)])


async def enviar_valores(ctx: Contexto, argumentos: dict) -> Efeito:
    mensalidade = await _hamilton(
        ctx, "perguntou o valor da mensalidade", "GET", _MENSALIDADE
    )
    if isinstance(mensalidade, Efeito):
        return mensalidade
    (texto,) = textos()["paciente.valor"].renderizar(
        {"valor": _reais(mensalidade["valor"]), "dia": mensalidade["dia_vencimento"]}
    )
    paciente = ctx.estado.campos_fluxo.get("paciente")
    if ctx.estado.para_quem == OUTRA and paciente:
        texto = horario._CONTRACAO.sub(
            r"d\1 ", texto.replace("A sua mensalidade", f"A mensalidade de {paciente}")
        )
    return Efeito(falas=[(texto, None)])


async def conferir_pagamento(ctx: Contexto, argumentos: dict) -> Efeito:
    """Em dia: o modelo diz. Não caiu: `comprovante.em_conferencia` sem a última frase (quem
    já é paciente não tem venda para seguir) e o código confere de novo em 15 minutos."""
    mensalidade = await _hamilton(
        ctx, "disse que pagou a mensalidade", "GET", _MENSALIDADE
    )
    if isinstance(mensalidade, Efeito):
        return mensalidade
    if _em_dia(mensalidade):
        return Efeito(
            nota_ao_modelo="O pagamento já aparece: a mensalidade está em dia. Diga isso em uma frase."
        )
    est.registrar_campos(
        ctx.estado,
        _reconferir_mensalidade_em=(relogio.agora() + RECONFERENCIA).isoformat(),
    )
    texto = textos()["comprovante.em_conferencia"].bolhas[0]
    return Efeito(falas=[(f"{texto.rsplit('. ', 1)[0]}.", None)])


async def reconferir_mensalidade(ctx: Contexto) -> Efeito:
    """Os 15 minutos depois do comprovante: em dia, nada sai. Não caiu, ou o Hamilton não
    respondeu: `pagamento_nao_aparece`, que só avisa; a coordenadora confere no Asaas."""
    est.registrar_campos(ctx.estado, _reconferir_mensalidade_em=None)
    mensalidade = await _hamilton(
        ctx, "disse que pagou a mensalidade", "GET", _MENSALIDADE
    )
    if isinstance(mensalidade, dict) and _em_dia(mensalidade):
        return Efeito()
    return Efeito(chamar_coordenadora=_NAO_APARECE)


async def trocar_forma_pagamento(ctx: Contexto, argumentos: dict) -> Efeito:
    """`pagamento.forma`, sozinha; a escolha é lida pelo prompt de pagamento, dados e horário."""
    pergunta = pagamento_dados._fala(
        ctx.estado,
        textos()["pagamento.forma"].bolhas[0],
        pagamento_dados._bot(*pagamento_dados.FORMAS),
    )
    return Efeito(falas=[pergunta], nova_etapa="forma_pagamento")


async def _escolher_forma(ctx: Contexto, argumentos: dict) -> Efeito:
    forma = pagamento_dados.FORMAS[argumentos["botao"]]
    entrega = await _hamilton(
        ctx, "pediu para trocar a forma de pagar", "POST", _FORMA, json={"forma": forma}
    )
    if isinstance(entrega, Efeito):
        return entrega
    if not (entrega.get("link") or entrega.get("pix_copia_e_cola")):
        # O Hamilton não concluiu a troca e abriu pendência para a coordenação.
        est.registrar_campos(ctx.estado, _botoes_pendentes=None)
        return Efeito(
            nova_etapa="paciente",
            nota_ao_modelo="A troca da forma de pagar ficou com a coordenação da clínica, que "
            "vai mandar o link por aqui. Diga isso em uma frase.",
        )
    est.registrar_campos(ctx.estado, forma_pagamento=forma, _botoes_pendentes=None)
    return Efeito(
        falas=pagamento_dados._falas_do_link(forma, entrega), nova_etapa="paciente"
    )


async def _desistir_da_forma(ctx: Contexto, argumentos: dict) -> Efeito:
    est.registrar_campos(ctx.estado, _botoes_pendentes=None)
    return Efeito(
        nova_etapa="paciente",
        nota_ao_modelo="Ela desistiu de trocar a forma de pagar: nada mudou. Diga isso em uma frase.",
    )


async def iniciar_troca(ctx: Contexto, argumentos: dict) -> Efeito:
    """Volta à escolha do horário, com a clínica e a faixa da mensalidade. A troca no
    Hamilton só marca o pedido (idempotente): o vínculo antigo é encerrado com o motivo
    "troca", sem mexer na assinatura, na mesma transação da marcação nova."""
    estado = ctx.estado
    pedido = "pediu para trocar de terapeuta"
    mensalidade = await _hamilton(ctx, pedido, "GET", _MENSALIDADE)
    if isinstance(mensalidade, Efeito):
        return mensalidade
    troca = await _hamilton(ctx, pedido, "POST", _TROCA, json={})
    if isinstance(troca, Efeito):
        return troca
    if clinica := _CLINICA.get(mensalidade.get("clinica")):
        est.registrar_campos(
            estado, clinica=clinica, faixa=_FAIXA.get(mensalidade.get("faixa"))
        )
    est.registrar_campos(
        estado,
        paciente_hamilton_id=_paciente_id(estado),
        _mensalidade=mensalidade["mensalidade"],
        o_que_quer_diferente=(argumentos.get("quer_diferente") or "").strip() or None,
        _terapeuta_anterior=troca["terapeuta_anterior"],
        _troca_depois_da_primeira_sessao=troca["primeira_sessao_realizada"],
        _etapa_antes_da_troca=estado.etapa,
        _rodadas_horario=0,
        _opcoes_horario=None,
        _disponibilidade_horario=None,
    )
    # Ficha achada só pelo reconhecimento: o Hamilton acha pelo telefone do próprio paciente.
    estado.para_quem = estado.para_quem or SI
    efeito = _pedir_disponibilidade(estado)
    efeito.nova_etapa = "troca_horario"
    return efeito


async def _escolher_horario_da_troca(ctx: Contexto, argumentos: dict) -> Efeito:
    """O botão do horário da venda. Marcado, a coordenadora é avisada (para falar com quem
    atendia) e a conversa volta ao modo paciente, ou a `marcado` antes da primeira sessão."""
    # confirmacao → acompanhamento → este módulo: no topo, import circular
    from app.sofia2 import confirmacao, modo_equipe

    campos = ctx.estado.campos_fluxo
    pendencia_antiga = campos.get("_pendencia_id")
    efeito = await horario.FERRAMENTAS["como_botao"].executar(ctx, argumentos)
    resumo = "vai trocar de terapeuta"
    if efeito.nova_etapa == "marcado":
        if campos.get("_troca_depois_da_primeira_sessao"):
            efeito.nova_etapa = "paciente"
        else:
            # A confirmação recomeça do zero, com a sessão da marcação nova.
            if pendencia_antiga:
                await confirmacao.fechar_pendencias(ctx.session, pendencia_antiga)
                try:
                    await modo_equipe.fechar_pendencia(
                        ctx.hamilton,
                        pendencia_antiga,
                        "Troca de terapeuta antes da sessão.",
                    )
                except HamiltonError:
                    resumo += f"; feche no Hamilton a pendência {pendencia_antiga}"
            est.registrar_campos(
                ctx.estado,
                _sessao_em=None,
                _confirmacoes=[],
                _pendencia_id=None,
                sessao_confirmada=None,
                _alertar_nao_resolvida=False,
            )
        efeito.chamar_coordenadora = ("troca_de_terapeuta", resumo)
    return efeito


async def _desistir_da_troca(ctx: Contexto, argumentos: dict) -> Efeito:
    """Limpa o pedido no Hamilton, senão uma marcação futura encerraria o vínculo."""
    limpeza = await _hamilton(ctx, "desistiu de trocar de terapeuta", "DELETE", _TROCA)
    return Efeito(
        nova_etapa=ctx.estado.campos_fluxo.get("_etapa_antes_da_troca") or "paciente",
        nota_ao_modelo="Ela desistiu de trocar de terapeuta: nada mudou, ela segue com quem "
        "a atende. Diga isso em uma frase.",
        chamar_coordenadora=limpeza.chamar_coordenadora
        if isinstance(limpeza, Efeito)
        else None,
    )


def _desistir(descricao: str, executar) -> Ferramenta:
    return Ferramenta(schema("desistir", descricao, {}), executar)


INICIAR_TROCA = Ferramenta(
    schema(
        "iniciar_troca",
        "Ela decidiu trocar de terapeuta: volta à escolha do horário.",
        {
            "quer_diferente": {
                "type": "string",
                "description": "o que ela quer diferente na próxima pessoa, se disse",
            }
        },
    ),
    iniciar_troca,
)

FERRAMENTAS = {
    "iniciar_troca": INICIAR_TROCA,
    "enviar_segunda_via": Ferramenta(
        schema(
            "enviar_segunda_via",
            "Envia o texto pronto com o link da mensalidade em aberto.",
            {},
        ),
        enviar_segunda_via,
    ),
    "trocar_forma_pagamento": Ferramenta(
        schema(
            "trocar_forma_pagamento",
            "Começa a troca da forma de pagar: manda a pergunta da forma com os botões.",
            {},
        ),
        trocar_forma_pagamento,
    ),
    "conferir_pagamento": Ferramenta(
        schema(
            "conferir_pagamento",
            "Confere no Asaas o pagamento que ela diz que fez ou de que mandou comprovante.",
            {},
        ),
        conferir_pagamento,
    ),
    "enviar_valores": Ferramenta(
        schema(
            "enviar_valores",
            "Envia o texto pronto com o valor da mensalidade e o dia do vencimento dela.",
            {},
        ),
        enviar_valores,
    ),
}

FERRAMENTAS_FORMA = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque no botão faria, quando ela escolhe a forma por escrito.",
            {"botao": {"type": "string", "enum": list(pagamento_dados.FORMAS)}},
            ("botao",),
        ),
        _escolher_forma,
    ),
    "oferecer_escolha": pagamento_dados._OFERECER_ESCOLHA,
    "desistir": _desistir(
        "Ela não quer mais trocar a forma de pagar: fica a forma de hoje.",
        _desistir_da_forma,
    ),
}

FERRAMENTAS_TROCA = {
    **horario.FERRAMENTAS,
    "como_botao": Ferramenta(
        horario.FERRAMENTAS["como_botao"].schema, _escolher_horario_da_troca
    ),
    "desistir": _desistir(
        "Ela não quer mais trocar de terapeuta: segue com quem a atende.",
        _desistir_da_troca,
    ),
}

ETAPAS: dict[str, tuple[str, dict[str, Ferramenta]]] = {
    "paciente": (PROMPT, FERRAMENTAS),
    "forma_pagamento": (PROMPT_PAGAMENTO_DADOS_HORARIO, FERRAMENTAS_FORMA),
    "troca_horario": (PROMPT_PAGAMENTO_DADOS_HORARIO, FERRAMENTAS_TROCA),
}
