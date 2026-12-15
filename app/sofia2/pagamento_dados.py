"""Etapas 9 (pagamento) e 10 (dados que faltam) da terapia: contratos.md, "Pagamento, dados e
horário"; especificação da terapia, etapas 9 e 10 e seção 13.

A cobrança é a do Hamilton (Asaas, `cobranca_hamilton`), que pede nome, CPF e CEP de quem
paga já na criação: a Sofia oferece as formas, pede esses dados e só então manda o link.
Campos em `estado.campos_fluxo` (o CPF nunca entra aqui):
    clinica, faixa, reserva: da decisão e das faixas
    valor, forma_pagamento: pix_automatico, pix_mes ou cartao
    pagamento: "aguardando", "em_conferencia" ou "confirmado"
    nome_completo: de quem faz a terapia; genero; whatsapp_paciente
    quem_chama: "paciente" ou "quem_marcou" (terapia para outra pessoa)
    dados_confirmados: depois de [Tudo certo]
    _mensalidade: id no Hamilton; _link_pagamento: link ou Pix copia e cola (lembrete)
    _botoes_pendentes: botões do passo pendente (`oferecer_escolha`)
    _reconferir_pagamento_em: iso; quem roda a fila chama `reconferir_pagamento`
    _desvio_data_feito: o desvio de quem só começa mais adiante já aconteceu nesta venda
"""

import base64
import logging
import re
from datetime import date, datetime, timedelta

from app.services import whatsapp_client
from app.services.hamilton_client import (
    HamiltonError,
    normalizar_telefone,
    telefone_valido,
)
from app.sofia2 import cobranca_hamilton, faixas
from app.sofia2 import estado as est
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, Imagem, schema
from app.sofia2.escolha import CLINICA_ALLOS, CLINICA_ESCOLA
from app.sofia2.identificacao_descoberta import (
    MAIORIDADE,
    OUTRA,
    SI,
    _pedir_disponibilidade,
)
from app.sofia2.relogio import agora
from app.sofia2.textos import MAX_CARACTERES_BOTAO, textos

FORMAS = {
    "Pix Automático": "pix_automatico",
    "Pix todo mês": "pix_mes",
    "Cartão": "cartao",
}
CLINICAS = {"Clínica Allos": CLINICA_ALLOS, "Clínica-escola": CLINICA_ESCOLA}
TUDO_CERTO, CORRIGIR = "Tudo certo", "Corrigir"
CHAMAR_PACIENTE, FALAR_COMIGO = "Chamar o paciente", "Falar comigo"
PACIENTE, QUEM_MARCOU = "paciente", "quem_marcou"
ADIAR_ALEM_DE = timedelta(days=14)
RECONFERENCIA = timedelta(minutes=15)
SESSAO_DA_FAIXA = {200: "50", 150: "37,50"}  # mensalidade ÷ 4 sessões
_BOTAO_DA_FAIXA = {faixa: botao for botao, faixa in faixas.FAIXA_DO_BOTAO.items()}

logger = logging.getLogger(__name__)


def _bot(*titulos: str) -> Botoes:
    return [(t, t) for t in titulos]


def _fala(
    estado, texto: str, botoes: Botoes | None = None
) -> tuple[str, Botoes | None]:
    """A fala do passo pendente; guarda os botões para `oferecer_escolha`."""
    est.registrar_campos(estado, _botoes_pendentes=botoes)
    return texto, botoes


def _faixa(estado) -> int | None:
    campos = estado.campos_fluxo
    faixa = campos.get("faixa")
    return (
        faixa
        if campos.get("clinica") == CLINICA_ESCOLA and faixa in _BOTAO_DA_FAIXA
        else None
    )


def _reserva_vencida(estado, faixa: int | None) -> bool:
    return bool(faixa) and not faixas._reserva_aberta(
        estado.campos_fluxo.get("reserva"), agora()
    )


async def _conferir_vaga_de_novo(ctx: Contexto, faixa: int) -> Efeito:
    """Reserva vencida: antes de qualquer link, a vaga da faixa é conferida de novo."""
    efeito = await faixas.como_botao(ctx, {"botao": _BOTAO_DA_FAIXA[faixa]})
    efeito.nova_etapa = "faixas"
    return efeito


def _primeiro_nome(nome: str | None) -> str:
    return next(iter((nome or "").split()), "").casefold()


async def entrar_no_pagamento(ctx: Contexto) -> Efeito:
    """A mensagem do pagamento, logo depois de qualquer escolha que leva a ele: o valor da
    clínica ou da faixa (com a reserva) e as formas de pagar. Quem só começa a mais de duas
    semanas não é cobrado agora (uma vez por venda): passa ao prompt das objeções."""
    estado = ctx.estado
    campos = estado.campos_fluxo
    comeca = campos.get("comeca_a_partir_de")
    if (
        comeca
        and not campos.get("_desvio_data_feito")
        and date.fromisoformat(comeca) > agora().date() + ADIAR_ALEM_DE
    ):
        est.registrar_campos(estado, _desvio_data_feito=True)
        return Efeito(
            nova_etapa="objecoes",
            nota_ao_modelo=f"Ela só pode começar a partir de {comeca}: não cobre agora. Diga "
            "que ela não precisa pagar agora e combine o dia de chamá-la, perto dessa data "
            "(programar_retomada).",
        )
    faixa = _faixa(estado)
    if _reserva_vencida(estado, faixa):
        return await _conferir_vaga_de_novo(ctx, faixa)
    valor = cobranca_hamilton.VALORES[campos["clinica"], faixa]
    est.registrar_campos(
        estado,
        valor=valor,
        forma_pagamento=None,
        pagamento="aguardando",
        _mensalidade=None,
        _link_pagamento=None,
    )
    (bolha_1,) = textos()["pagamento.valor"].renderizar({"valor": valor})
    if faixa:
        ate = datetime.fromisoformat(campos["reserva"]["ate"]).date()
        (reserva,) = textos()["pagamento.reserva_faixa"].renderizar(
            {"amanhã | hoje": "hoje" if ate == agora().date() else "amanhã"}
        )
        primeira, _, resto = bolha_1.partition(". ")
        bolha_1 = f"{primeira}. {reserva} {resto}"
    forma = textos()["pagamento.forma"].bolhas[0]
    return Efeito(
        falas=[(bolha_1, None), _fala(estado, forma, _bot(*FORMAS))],
        nova_etapa="pagamento",
    )


async def _botao_pagamento(ctx: Contexto, argumentos: dict) -> Efeito:
    estado, botao = ctx.estado, argumentos["botao"]
    if botao in CLINICAS:
        mudanca = {"faixa": None, "reserva": None} if botao == "Clínica Allos" else {}
        est.registrar_campos(estado, clinica=CLINICAS[botao], **mudanca)
        return await entrar_no_pagamento(ctx)
    faixa = _faixa(estado)
    if _reserva_vencida(estado, faixa):
        return await _conferir_vaga_de_novo(ctx, faixa)
    est.registrar_campos(estado, forma_pagamento=FORMAS[botao], _botoes_pendentes=None)
    return Efeito(falas=[(_pedido_do_pagador(estado), None)])


def _pedido_do_pagador(estado) -> str:
    """Só o que falta: o CPF, o sobrenome e o CPF, ou o nome completo e o CPF."""
    partes = len((estado.nome or "").split())
    bolhas = textos()["pagamento.dados_pagador"].bolhas
    return bolhas[0] if partes >= 2 else bolhas[1] if partes == 1 else bolhas[2]


def _falas_do_link(forma: str, entrega: dict) -> list[tuple[str, None]]:
    """Texto do Alan; no Pix, o lugar do link leva o copia e cola do Asaas."""
    link = entrega["link"] or entrega["pix_copia_e_cola"]
    return [
        (b, None)
        for b in textos()[f"pagamento.link_{forma}"].renderizar({"link": link})
    ]


async def registrar_pagador(ctx: Contexto, argumentos: dict) -> Efeito:
    """Cria a mensalidade no Hamilton e manda o link. O CPF vai só ao Hamilton."""
    estado = ctx.estado
    forma = estado.campos_fluxo.get("forma_pagamento")
    if not forma:
        return Efeito(
            nota_ao_modelo="Nada registrado: ela ainda não escolheu como pagar. Ofereça as "
            "formas (oferecer_escolha)."
        )
    faixa = _faixa(estado)
    if _reserva_vencida(estado, faixa):
        return await _conferir_vaga_de_novo(ctx, faixa)
    nome = (argumentos.get("nome") or estado.nome or "").strip()
    if len(nome.split()) < 2:
        return Efeito(
            nota_ao_modelo="Nada registrado: a nota fiscal precisa do nome completo de quem "
            "paga. Peça só o que falta (o sobrenome) e registre com registrar_pagador."
        )
    pagador = {
        "nome": nome,
        "cpf": re.sub(r"\D", "", argumentos["cpf"]),
    }
    try:
        entrega = await cobranca_hamilton.criar_mensalidade(
            ctx.hamilton,
            str(estado.conversa_id),
            pagador,
            forma,
            estado.campos_fluxo["clinica"],
            faixa,
        )
    except cobranca_hamilton.DadosRecusados as erro:
        return Efeito(
            nota_ao_modelo=f"Cobrança não criada: o sistema recusou {', '.join(erro.campos)}. "
            "Peça de novo só isso e registre com registrar_pagador."
        )
    except HamiltonError:
        return Efeito(
            chamar_coordenadora=(
                "outro",
                "a cobrança da primeira mensalidade não foi criada",
            )
        )
    if estado.para_quem == SI and _primeiro_nome(nome) == _primeiro_nome(estado.nome):
        est.registrar_campos(estado, nome_completo=nome)
    est.registrar_campos(
        estado,
        _mensalidade=entrega["mensalidade"],
        _link_pagamento=entrega["link"] or entrega["pix_copia_e_cola"],
    )
    falas = _falas_do_link(forma, entrega)
    if forma == "pix_automatico" and entrega.get("pix_imagem"):
        try:
            media = await whatsapp_client.subir_midia(
                base64.b64decode(entrega["pix_imagem"]), "image/png", "pix.png"
            )
            falas.append((Imagem(media), None))
        except whatsapp_client.WhatsAppError:
            logger.warning(
                "QR do Pix Automático não subiu (conversa %s)", estado.conversa_id
            )
    return Efeito(falas=falas)


async def conferir_pagamento(ctx: Contexto, argumentos: dict) -> Efeito:
    """Ela diz que pagou ou manda comprovante. Caiu: segue. Não caiu: em conferência, a venda
    segue para os dados e o código confere de novo em 15 minutos."""
    estado = ctx.estado
    mensalidade = estado.campos_fluxo.get("_mensalidade")
    if not mensalidade:
        return Efeito(
            nota_ao_modelo="Ainda não há cobrança para ela: o link só sai depois da forma de "
            "pagar e dos dados de quem paga. Volte ao passo pendente."
        )
    try:
        pago = (
            await cobranca_hamilton.consultar_mensalidade(ctx.hamilton, mensalidade)
        )["pago"]
    except HamiltonError:
        pago = False
    if pago:
        return await confirmar_pagamento(ctx)
    est.registrar_campos(
        estado,
        pagamento="em_conferencia",
        _reconferir_pagamento_em=(agora() + RECONFERENCIA).isoformat(),
    )
    seguinte = _entrar_nos_dados(estado, confirmado=False)
    seguinte.falas.insert(0, (textos()["comprovante.em_conferencia"].bolhas[0], None))
    return seguinte


async def confirmar_pagamento(ctx: Contexto) -> Efeito:
    """O pagamento caiu. Quem já seguiu para os dados com ele em conferência não recebe nada."""
    estado = ctx.estado
    ja_seguiu = estado.etapa != "pagamento"
    est.registrar_campos(estado, pagamento="confirmado", _reconferir_pagamento_em=None)
    if ja_seguiu:
        return Efeito()
    return _entrar_nos_dados(estado, confirmado=True)


async def reconferir_pagamento(ctx: Contexto) -> Efeito:
    """Os 15 minutos depois do comprovante: caiu, confirma; não caiu, avisa a coordenadora."""
    estado = ctx.estado
    if estado.campos_fluxo.get("pagamento") == "confirmado":
        return Efeito()
    est.registrar_campos(estado, _reconferir_pagamento_em=None)
    situacao = await cobranca_hamilton.consultar_mensalidade(
        ctx.hamilton, estado.campos_fluxo["_mensalidade"]
    )
    if situacao["pago"]:
        return await confirmar_pagamento(ctx)
    return Efeito(
        chamar_coordenadora=(
            "pagamento_nao_aparece",
            "disse que pagou, e o pagamento não aparece no Asaas",
        )
    )


def _pedido(estado) -> str | None:
    """Bolha 2 de `dados.abertura`: tudo o que falta numa pergunta só."""
    falta_nome = not estado.campos_fluxo.get("nome_completo")
    falta_idade = estado.idade is None
    if not (falta_nome or falta_idade):
        return None
    bolhas = textos()["dados.abertura"].renderizar(
        {"paciente": "quem vai fazer a terapia"}
    )
    if estado.para_quem == SI:
        if not falta_nome:
            return bolhas[1]
        return bolhas[2] if falta_idade else bolhas[2].replace(" e a sua idade", "")
    return bolhas[3] if falta_idade else bolhas[3].replace(" e a idade", "")


def _resumo(estado) -> str:
    campos = estado.campos_fluxo
    nome = campos["nome_completo"]
    if estado.para_quem == SI:
        indice = 0
    else:
        indice = 1 if campos["quem_chama"] == PACIENTE else 2
    return textos()["dados.resumo"].renderizar(
        {
            "nome completo": nome,
            "idade": estado.idade,
            "primeiro nome": nome.split()[0],
            "WhatsApp do paciente": campos.get("whatsapp_paciente") or "",
        }
    )[indice]


def _proximo_dado(estado) -> Efeito:
    """O passo seguinte dos dados: o pedido, quem o terapeuta chama, o WhatsApp do paciente
    ou o resumo com [Tudo certo] [Corrigir]."""
    if pedido := _pedido(estado):
        return Efeito(falas=[_fala(estado, pedido)])
    if estado.para_quem == OUTRA:
        primeiro = estado.campos_fluxo["nome_completo"].split()[0]
        if not estado.campos_fluxo.get("quem_chama"):
            if estado.idade < MAIORIDADE:
                est.registrar_campos(estado, quem_chama=QUEM_MARCOU)
            else:
                (texto,) = textos()["dados.quem_chama"].renderizar(
                    {"paciente": primeiro}
                )
                titulo = f"Chamar {primeiro}"
                if len(titulo) > MAX_CARACTERES_BOTAO:
                    titulo = "Chamar direto"
                botoes = [(CHAMAR_PACIENTE, titulo), (FALAR_COMIGO, FALAR_COMIGO)]
                return Efeito(falas=[_fala(estado, texto, botoes)])
        campos = estado.campos_fluxo
        if campos["quem_chama"] == PACIENTE and not campos.get("whatsapp_paciente"):
            (texto,) = textos()["dados.whatsapp_paciente"].renderizar(
                {"paciente": primeiro}
            )
            return Efeito(falas=[_fala(estado, texto)])
    return Efeito(falas=[_fala(estado, _resumo(estado), _bot(TUDO_CERTO, CORRIGIR))])


def _entrar_nos_dados(estado, confirmado: bool) -> Efeito:
    """`dados.abertura`: "Recebi o seu pagamento." só com o pagamento confirmado."""
    abertura = textos()["dados.abertura"].bolhas[0]
    if not confirmado:
        abertura = abertura.removeprefix("Recebi o seu pagamento. ")
    seguinte = _proximo_dado(estado)
    seguinte.falas.insert(0, (abertura, None))
    seguinte.nova_etapa = "dados"
    return seguinte


async def registrar_dados(ctx: Contexto, argumentos: dict) -> Efeito:
    """Grava o que veio e manda o passo seguinte. Menor que procura para si: sem resumo."""
    estado = ctx.estado
    campos = {}
    if nome := (argumentos.get("nome_completo") or "").strip():
        campos["nome_completo"] = nome
    if argumentos.get("genero") in ("F", "M"):
        campos["genero"] = argumentos["genero"]
    if argumentos.get("whatsapp_paciente"):
        telefone = normalizar_telefone(argumentos["whatsapp_paciente"])
        if not telefone_valido(telefone):
            return Efeito(
                nota_ao_modelo="Nada registrado: o WhatsApp do paciente não é um número "
                "válido. Peça de novo, com o DDD."
            )
        campos["whatsapp_paciente"] = telefone
    if isinstance(argumentos.get("idade"), int):
        estado.idade = argumentos["idade"]
    est.registrar_campos(estado, **campos, dados_confirmados=False)
    if (
        estado.para_quem == SI
        and estado.idade is not None
        and estado.idade < MAIORIDADE
    ):
        est.registrar_campos(estado, menor_de_idade=True)
        return Efeito(
            nota_ao_modelo="Menor de idade procurando para si: os dados não seguem. Diga, com "
            "gentileza e sem sermão, que para seguir é preciso que um responsável entre em "
            "contato, e chame a coordenadora (chamar_coordenadora, motivo outro)."
        )
    return _proximo_dado(estado)


async def _botao_dados(ctx: Contexto, argumentos: dict) -> Efeito:
    estado, botao = ctx.estado, argumentos["botao"]
    pendentes = [tuple(b) for b in estado.campos_fluxo.get("_botoes_pendentes") or []]
    if botao in (TUDO_CERTO, CORRIGIR) and (botao, botao) not in pendentes:
        return _proximo_dado(estado)
    if botao == TUDO_CERTO:
        est.registrar_campos(estado, dados_confirmados=True, _botoes_pendentes=None)
        return _pedir_disponibilidade(estado)
    if botao == CORRIGIR:
        est.registrar_campos(estado, _botoes_pendentes=None)
        return Efeito(
            nota_ao_modelo="Ela quer corrigir os dados: pergunte o que mudar e registre com "
            "registrar_dados."
        )
    est.registrar_campos(
        estado, quem_chama=PACIENTE if botao == CHAMAR_PACIENTE else QUEM_MARCOU
    )
    return _proximo_dado(estado)


async def oferecer_escolha(ctx: Contexto, argumentos: dict) -> Efeito:
    botoes = ctx.estado.campos_fluxo.get("_botoes_pendentes")
    if not botoes:
        return Efeito(
            nota_ao_modelo="O passo pendente não tem botões: pergunte de novo, com as suas palavras."
        )
    return Efeito(falas=[(argumentos["texto"], [tuple(b) for b in botoes])])


async def enviar_valores(ctx: Contexto, argumentos: dict) -> Efeito:
    faixa = _faixa(ctx.estado)
    if faixa:
        (texto,) = textos()["preco.valores_faixa"].renderizar(
            {"faixa": faixa, "sessão da faixa": SESSAO_DA_FAIXA[faixa]}
        )
    else:
        texto = textos()["preco.valores"].bolhas[0]
    return Efeito(falas=[(texto, None)])


def _como_botao(botoes, executar) -> Ferramenta:
    return Ferramenta(
        schema(
            "como_botao",
            'Faz o que o toque no botão faria, quando a pessoa escolhe por escrito. "Chamar o '
            'paciente" é o botão "Chamar <nome>" ou "Chamar direto".',
            {"botao": {"type": "string", "enum": list(botoes)}},
            ("botao",),
        ),
        executar,
    )


_OFERECER_ESCOLHA = Ferramenta(
    schema(
        "oferecer_escolha",
        "Envia uma pergunta curta sua com os botões do passo pendente.",
        {"texto": {"type": "string"}},
        ("texto",),
    ),
    oferecer_escolha,
)
_ENVIAR_VALORES = Ferramenta(
    schema("enviar_valores", "Envia o texto pronto com os valores que ela viu.", {}),
    enviar_valores,
)

FERRAMENTAS_PAGAMENTO = {
    "como_botao": _como_botao([*FORMAS, *CLINICAS], _botao_pagamento),
    "oferecer_escolha": _OFERECER_ESCOLHA,
    "enviar_valores": _ENVIAR_VALORES,
    "registrar_pagador": Ferramenta(
        schema(
            "registrar_pagador",
            "CPF e, quando a Sofia ainda não tem, o nome completo de quem vai pagar; cria a "
            "cobrança e manda o link.",
            {
                "nome": {
                    "type": "string",
                    "description": "nome completo de quem paga. Omita se quem paga é quem "
                    "escreve e o nome completo dela já é conhecido; se ela deu só o sobrenome, "
                    "junte ao nome que ela já tinha dado. Se quem paga é outra pessoa, peça o "
                    "nome completo e o CPF dela.",
                },
                "cpf": {"type": "string", "description": "11 dígitos"},
            },
            ("cpf",),
        ),
        registrar_pagador,
    ),
    "conferir_pagamento": Ferramenta(
        schema(
            "conferir_pagamento",
            "Confere no Asaas o pagamento que ela diz que fez ou de que mandou comprovante.",
            {},
        ),
        conferir_pagamento,
    ),
}

FERRAMENTAS_DADOS = {
    "como_botao": _como_botao(
        [TUDO_CERTO, CORRIGIR, CHAMAR_PACIENTE, FALAR_COMIGO], _botao_dados
    ),
    "oferecer_escolha": _OFERECER_ESCOLHA,
    "enviar_valores": _ENVIAR_VALORES,
    "registrar_dados": Ferramenta(
        schema(
            "registrar_dados",
            "Os dados que ela deu; manda só o que veio.",
            {
                "nome_completo": {
                    "type": "string",
                    "description": "de quem vai fazer a terapia",
                },
                "idade": {
                    "type": "integer",
                    "description": "de quem vai fazer a terapia",
                },
                "genero": {
                    "type": "string",
                    "enum": ["F", "M"],
                    "description": "de quem vai fazer a terapia, só quando o nome ou o vínculo deixa claro",
                },
                "whatsapp_paciente": {"type": "string"},
            },
        ),
        registrar_dados,
    ),
}
