"""Contatos de acompanhamento (terapia; `acompanhamento.md` e `prompts/acompanhamento.md`).

Dois contatos, cada um uma etapa da terapia lida pelo prompt do acompanhamento:
- `pos_sessao`: depois de "Aconteceu" (ou do registro no Hamilton), uma vez só, por
  `pos_primeira_sessao`; não sai quando a terapia é para outro adulto.
- `sessenta`: 60 dias depois da descoberta, só para quem recebeu o aviso (`aviso_60_dias`).
  Quem, nesse dia, ainda espera para começar (fila, data de começo adiante, pagou e não
  começou, retomada combinada) recebe 60 dias depois da primeira sessão ou do fim da espera.

A pergunta pendente fica em `_passo_acompanhamento`; os campos do registro seguem os nomes
de `acompanhamento.md`. Pergunta não respondida não é repetida (`pular_pergunta` segue).
Ao fechar, ou em `outro_assunto`, quem está em terapia na Allos vai à etapa do modo
paciente; quem não está volta a ser tratado como quem volta a escrever (sem fluxo).
O lembrete dos 60 dias não sai: o modelo `sessenta_dias_lembrete` foi retirado (15/12).
"""

from datetime import date, datetime, timedelta

from app.services import config_negocio, conversation, inicio_contato, whatsapp_client
from app.services.hamilton_client import HamiltonError
from app.sofia2 import estado as est
from app.sofia2 import objecoes, relogio
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, schema
from app.sofia2.identificacao_descoberta import (
    FERRAMENTAS_DESCOBERTA,
    LISTA_DE_NOTAS,
    OUTRA,
    SI,
)
from app.sofia2.modelos import EstadoConversa
from app.sofia2.modo_paciente import INICIAR_TROCA
from app.sofia2.textos import textos

POS_SESSAO, SESSENTA = "pos_sessao", "sessenta"
ETAPA_PACIENTE = "paciente"
QUEM_VOLTA_A_ESCREVER = (None, None)
MODELO_POS_SESSAO = "pos_primeira_sessao"
MODELO_SESSENTA = "sessenta_dias_acompanhamento"
DIAS_ATE_O_CONTATO = timedelta(days=60)
MAIORIDADE = 18
EM_TERAPIA, SAIU, NAO_COMECOU = "A", "B", "C"
OUTRO_LUGAR = "Outro lugar"
_PASSO = "_passo_acompanhamento"
CATEGORIAS_DE_SAIDA = ["terapeuta", "valor", "horario", "ja_estava_melhor", "outro"]
# A pergunta pendente de cada passo, para o [Vamos retomar] e o lembrete do modelo.
PERGUNTA_DO_PASSO = {
    "problema": "pos_sessao.paciente",
    "o_que_aconteceu": "pos_sessao.o_que_aconteceu",
    "continuar": "pos_sessao.continuar",
    "nota_geral": "sessenta.nota_geral",
    "nota_problema": "sessenta.nota_problema",
    "situacao_B": "sessenta.continuou",
    "situacao_C": "sessenta.comecou",
    "indicacao": "sessenta.indicacao",
    "mais_importante": "sessenta.mais_importante",
    "o_que_foi": "sessenta.o_que_foi",
    "nota_nova": "sessenta.nota_nova",
    "nota_antes": "sessenta.nota_antes",
    "motivo_saida": "sessenta.motivo_saida",
}
_COM_NOTAS = {"nota_geral", "nota_problema", "nota_nova", "nota_antes"}
# Depois de cada pergunta principal, a seguinte; cada uma decide se vale para a pessoa.
_ORDEM_SESSENTA = (
    "nota_geral",
    "formulacao_antiga",
    "situacao",
    "mais_importante",
    "motivo_saida",
)

Falas = list[tuple[str, Botoes | None]]


def primeiro_nome(nome: str | None) -> str:
    """Variável de modelo nunca vai vazia (a Meta recusa): sem nome, "tudo bem"."""
    return nome.split()[0] if nome and nome.split() else "tudo bem"


def _terapeuta(campos: dict) -> str:
    """ "a Ana" / "o João" pelo gênero da tag; sem ela, só o nome."""
    nome = (campos.get("marcacao") or {}).get("primeiro_nome") or "o seu terapeuta"
    sexo = (campos.get("horario_escolhido") or {}).get("homem_mulher")
    return {"F": f"a {nome}", "M": f"o {nome}"}.get(sexo, nome)


def _botoes(nome: str) -> Botoes | None:
    return [(b, b) for b in textos()[nome].botoes] or None


def _pergunta(estado: EstadoConversa, passo: str) -> Efeito:
    """Manda a pergunta do passo e a marca como pendente."""
    est.registrar_campos(estado, **{_PASSO: passo})
    nome = PERGUNTA_DO_PASSO[passo]
    texto = textos()[nome]
    if passo == "indicacao":
        nomes = [i["nome_curto"] for i in estado.campos_fluxo["indicacoes_fora"]]
        botoes = [(n, n) for n in [*nomes, OUTRO_LUGAR]]
    else:
        botoes = LISTA_DE_NOTAS if passo in _COM_NOTAS else _botoes(nome)
    valores = {
        "nome": primeiro_nome(estado.nome),
        "terapeuta": _terapeuta(estado.campos_fluxo),
    }
    *antes, ultima = texto.renderizar(valores)
    return Efeito(falas=[*((b, None) for b in antes), (ultima, botoes)])


# --- Abertura dos contatos (relógio) ------------------------------------------


def abrir_contato_pos_sessao(estado: EstadoConversa) -> None:
    """Chamada no "Aconteceu": o contato sai no próximo horário de envio, uma vez só.
    Terapia para outro adulto não tem esse contato; para outra pessoa sem idade conhecida
    também não: quem escreveu não esteve na sessão, e sem saber que o paciente é menor não
    há como afirmar que o contato é com o responsável."""
    menor = estado.para_quem == OUTRA and estado.idade is not None and estado.idade < MAIORIDADE
    if not (estado.para_quem == SI or menor) or estado.campos_fluxo.get("data_contato_pos_sessao"):
        return
    est.registrar_campos(estado, _pos_sessao_pendente=True)


async def _iniciar(
    ctx: Contexto, janela: bool, nome: str, modelo: str, botoes: Botoes | None
) -> Falas:
    """Com a janela aberta, o texto vai direto (o agendador envia); fechada, sai o modelo."""
    (texto,) = textos()[nome].renderizar({"nome": primeiro_nome(ctx.estado.nome)})
    if janela:
        return [(texto, botoes)]
    await ctx.session.commit()
    resposta = await whatsapp_client.enviar_template(
        ctx.conversa.numero_whatsapp,
        modelo,
        [primeiro_nome(ctx.estado.nome)],
        botoes=[b for b, _ in botoes or []] or None,
    )
    await conversation.registrar_mensagem_enviada(
        ctx.session,
        ctx.conversa,
        texto,
        tipo="template",
        whatsapp_message_id=whatsapp_client.id_da_resposta(resposta),
    )
    return []


async def contato_pos_sessao(
    ctx: Contexto, ate: datetime | None, agora: datetime
) -> Falas | None:
    """Passo do relógio: `pos_primeira_sessao`, das 9h às 21h (ou direto, com a janela)."""
    estado = ctx.estado
    janela = inicio_contato.janela_aberta(ate, agora)
    if not estado.campos_fluxo.get("_pos_sessao_pendente") or not (
        janela or relogio.pode_enviar(quando=agora)
    ):
        return None
    est.registrar_campos(
        estado,
        _pos_sessao_pendente=False,
        data_contato_pos_sessao=agora.date().isoformat(),
        problema_processo="sem_resposta",
        decisao_terapeuta="sem_resposta",
        **{_PASSO: "problema"},
    )
    await est.mudar_etapa(ctx.session, estado, "terapia", POS_SESSAO, "relogio")
    return await _iniciar(
        ctx,
        janela,
        "pos_sessao.paciente",
        MODELO_POS_SESSAO,
        _botoes("pos_sessao.paciente"),
    )


def _esperando(estado: EstadoConversa, hoje: date) -> bool:
    """Ainda espera para começar por um motivo que a Sofia conhece."""
    campos = estado.campos_fluxo
    comeca = campos.get("comeca_a_partir_de")
    return bool(
        campos.get("fila")
        or (comeca and date.fromisoformat(comeca) > hoje)
        or (
            campos.get("pagamento") == "confirmado"
            and not campos.get("_sessao_aconteceu_em")
        )
        or estado.retomada_em
    )


def dia_dos_60(estado: EstadoConversa, hoje: date) -> tuple[date | None, bool]:
    """(o dia do contato, se gravou algo no estado). None enquanto a espera dura."""
    campos = estado.campos_fluxo
    dia = date.fromisoformat(campos["data_descoberta"]) + DIAS_ATE_O_CONTATO
    if hoje < dia:
        return dia, False
    gravou = False
    if not campos.get("_sessenta_esperou"):
        if not _esperando(estado, hoje):
            return dia, False
        est.registrar_campos(estado, _sessenta_esperou=True)
        gravou = True
    if sessao := campos.get("_sessao_aconteceu_em"):
        return date.fromisoformat(sessao) + DIAS_ATE_O_CONTATO, gravou
    if _esperando(estado, hoje):
        return None, gravou
    if not campos.get("_fim_da_espera_em"):
        est.registrar_campos(estado, _fim_da_espera_em=hoje.isoformat())
        return hoje + DIAS_ATE_O_CONTATO, True
    return date.fromisoformat(campos["_fim_da_espera_em"]) + DIAS_ATE_O_CONTATO, gravou


async def _situacao(ctx: Contexto) -> str:
    """A: em terapia na Allos; B: começou e saiu; C: não começou (consultada no dia)."""
    campos = ctx.estado.campos_fluxo
    if paciente_id := campos.get("paciente_hamilton_id"):
        vinculo = await ctx.hamilton._ler_sofia2(f"pacientes/{paciente_id}/vinculo/")
        if vinculo.get("terapeuta_atual") and vinculo.get("primeira_sessao_realizada"):
            return EM_TERAPIA
    return SAIU if campos.get("_sessao_aconteceu_em") else NAO_COMECOU


async def contato_sessenta(
    ctx: Contexto, ate: datetime | None, agora: datetime
) -> Falas | None:
    """Passo do relógio: a abertura dos 60 dias, que já traz a nota geral."""
    estado, campos = ctx.estado, ctx.estado.campos_fluxo
    if (
        estado.para_quem != SI
        or not campos.get("aviso_60_dias")
        or not campos.get("data_descoberta")
        or campos.get("data_contato_60_dias")
    ):
        return None
    hoje = agora.astimezone(relogio.FUSO).date()
    dia, gravou = dia_dos_60(estado, hoje)
    janela = inicio_contato.janela_aberta(ate, agora)
    if dia is None or hoje < dia or not (janela or relogio.pode_enviar(quando=agora)):
        return [] if gravou else None
    try:
        situacao = await _situacao(ctx)
    except HamiltonError:
        return [] if gravou else None
    est.registrar_campos(
        estado,
        situacao_hamilton=situacao,
        data_contato_60_dias=hoje.isoformat(),
        resposta_contato="sem_resposta",
        **{_PASSO: "nota_geral"},
    )
    await est.mudar_etapa(ctx.session, estado, "terapia", SESSENTA, "relogio")
    return await _iniciar(
        ctx,
        janela,
        "sessenta.abertura",
        MODELO_SESSENTA,
        LISTA_DE_NOTAS if janela else None,
    )


# --- Sequência dos 60 dias ----------------------------------------------------


def _fez_terapia(campos: dict) -> bool:
    situacao = campos.get("situacao_hamilton")
    return situacao in (EM_TERAPIA, SAIU) or campos.get("terapia_fora") == "sim"


def _proxima(estado: EstadoConversa, passo: str) -> Efeito | None:
    campos = estado.campos_fluxo
    situacao = campos.get("situacao_hamilton")
    if passo == "formulacao_antiga" and campos.get("formulacao"):
        est.registrar_campos(estado, **{_PASSO: passo})
        return Efeito(
            nota_ao_modelo="Reescreva no passado a formulação que ela confirmou na descoberta "
            "e envie por enviar_formulacao_antiga."
        )
    if passo == "situacao" and situacao in (SAIU, NAO_COMECOU):
        return _pergunta(estado, f"situacao_{situacao}")
    if passo == "mais_importante" and campos.get("formulacao") and _fez_terapia(campos):
        return _pergunta(estado, passo)
    if passo == "motivo_saida" and situacao == SAIU:
        return _pergunta(estado, passo)
    return None


def _seguir(estado: EstadoConversa, feito: str) -> Efeito:
    """A pergunta principal depois de `feito` que vale para a pessoa; sem nenhuma, o fechamento."""
    for passo in _ORDEM_SESSENTA[_ORDEM_SESSENTA.index(feito) + 1 :]:
        if efeito := _proxima(estado, passo):
            return efeito
    return _fechar_sessenta(estado)


def melhorou(campos: dict) -> bool:
    """Subiu na nota geral e desceu na do problema (a nova, se o mais importante foi outra
    coisa). Só contam os pares completos; sem nenhum, não melhorou."""
    if campos.get("mais_importante") == "outra":
        problema = (campos.get("nova_nota_antes"), campos.get("nova_nota_agora"))
    else:
        problema = (
            campos.get("nota_problema_antes"),
            campos.get("nota_problema_depois"),
        )
    geral = (campos.get("nota_geral_antes"), campos.get("nota_geral_depois"))
    comparacoes = []
    if None not in geral:
        comparacoes.append(geral[1] > geral[0])
    if None not in problema:
        comparacoes.append(problema[1] < problema[0])
    return bool(comparacoes) and all(comparacoes)


def _com_ou_sem_frase(estado: EstadoConversa, nome: str) -> str:
    """A ideia de ajudar fora da Allos chega à pessoa no máximo duas vezes."""
    if objecoes._ouviu_a_frase(estado):
        return f"{nome}_sem_frase"
    objecoes._contar_frase(estado)
    return nome


def _destino(estado: EstadoConversa):
    em_terapia = estado.etapa == POS_SESSAO or (
        estado.campos_fluxo.get("situacao_hamilton") == EM_TERAPIA
    )
    return ("terapia", ETAPA_PACIENTE) if em_terapia else QUEM_VOLTA_A_ESCREVER


def _fechar(
    estado: EstadoConversa, falas: Falas | None = None, nota: str | None = None
) -> Efeito:
    est.registrar_campos(estado, **{_PASSO: None})
    return Efeito(falas=falas or [], nova_etapa=_destino(estado), nota_ao_modelo=nota)


def _fechar_sessenta(estado: EstadoConversa, modelo_fechou: bool = False) -> Efeito:
    campos = estado.campos_fluxo
    situacao, foi_melhor = campos.get("situacao_hamilton"), melhorou(campos)
    pedido = None
    if situacao == EM_TERAPIA and foi_melhor:
        # Sem o link no painel, o pedido de avaliação não sai e vale o de indicação.
        sem_avaliacao = campos.get("pedido_google_enviado") or not config_negocio.valor("link_google")
        pedido = "indicacao" if sem_avaliacao else "avaliacao"
        nome = f"sessenta.fechamento_{pedido}"
    elif situacao == EM_TERAPIA:
        nome = "sessenta.fechamento_troca"
    elif campos.get("terapia_fora") == "sim":
        nome = "sessenta.fechamento_agradecimento"
    elif situacao == SAIU:
        nome = _com_ou_sem_frase(estado, "sessenta.fechamento_voltar")
    else:
        nome = _com_ou_sem_frase(estado, "sessenta.fechamento_comecar")
    est.registrar_campos(
        estado,
        melhorou=foi_melhor,
        pedido_final=pedido or "nenhum",
        resposta_contato="adiou_e_respondeu" if campos.get("_adiou") else "respondeu",
        terapia_fora=campos.get("terapia_fora") or "nao_se_aplica",
    )
    if pedido == "avaliacao":
        est.registrar_campos(estado, pedido_google_enviado=True)
    if modelo_fechou:
        return _fechar(estado)
    bolhas = textos()[nome].renderizar(
        {"link_google": config_negocio.valor("link_google")}
        if pedido == "avaliacao"
        else {}
    )
    return _fechar(estado, [(b, None) for b in bolhas])


# --- Ferramentas --------------------------------------------------------------


def _continuar(estado: EstadoConversa) -> Efeito:
    return _pergunta(estado, "continuar")


def _tocar_pos_sessao(estado: EstadoConversa, passo: str, botao: str) -> Efeito | None:
    if passo == "problema" and botao == "Tudo certo":
        est.registrar_campos(estado, problema_processo="nao")
        return _continuar(estado)
    if passo == "problema" and botao == "Teve, sim":
        est.registrar_campos(estado, problema_processo="sim")
        return _pergunta(estado, "o_que_aconteceu")
    if passo == "continuar" and botao == "Quero continuar":
        est.registrar_campos(estado, decisao_terapeuta="continuar")
        campos = estado.campos_fluxo
        if (
            campos.get("problema_processo") == "nao"
            and not campos.get("pedido_google_enviado")
            and config_negocio.valor("link_google")
        ):
            est.registrar_campos(estado, pedido_google_enviado=True)
            bolhas = textos()["pos_sessao.fechamento_google"].renderizar(
                {"link_google": config_negocio.valor("link_google")}
            )
        else:
            bolhas = textos()["pos_sessao.fechamento_problema"].bolhas
        return _fechar(estado, [(b, None) for b in bolhas])
    if passo == "continuar" and botao == "Quero trocar":
        est.registrar_campos(estado, decisao_terapeuta="trocar", **{_PASSO: "troca"})
        return Efeito(
            nota_ao_modelo="Ela quer trocar de terapeuta: receba sem tom de problema, pergunte "
            "uma vez se há algo que ela quer diferente na próxima pessoa e chame iniciar_troca."
        )
    return None


def _tocar_sessenta(estado: EstadoConversa, passo: str, botao: str) -> Efeito | None:
    campos = estado.campos_fluxo
    if passo == "situacao_B" and botao in ("Continuei", "Não continuei"):
        est.registrar_campos(
            estado, terapia_fora="sim" if botao == "Continuei" else "nao"
        )
        return _seguir(estado, "situacao")
    if passo == "situacao_C" and botao in ("Comecei", "Não comecei"):
        est.registrar_campos(
            estado, terapia_fora="sim" if botao == "Comecei" else "nao"
        )
        if botao == "Comecei" and campos.get("indicacoes_fora"):
            return _pergunta(estado, "indicacao")
        return _seguir(estado, "situacao")
    if passo == "indicacao":
        nomes = [i["nome_curto"] for i in campos.get("indicacoes_fora") or []]
        if botao in (*nomes, OUTRO_LUGAR):
            est.registrar_campos(estado, indicacao_usada=botao)
            return _seguir(estado, "situacao")
    if passo == "mais_importante" and botao == "Foi aquilo":
        est.registrar_campos(estado, mais_importante="aquilo")
        return _seguir(estado, "mais_importante")
    if passo == "mais_importante" and botao == "Outra coisa":
        est.registrar_campos(estado, mais_importante="outra")
        return _pergunta(estado, "o_que_foi")
    if (
        passo == "o_que_foi"
        and botao == "É isso"
        and campos.get("_formulacao_proposta")
    ):
        est.registrar_campos(estado, nova_formulacao=campos["_formulacao_proposta"])
        return _pergunta(estado, "nota_nova")
    if passo == "o_que_foi" and botao == "Não é bem isso":
        return Efeito(
            nota_ao_modelo="Pergunte o que ficou faltando e reformule uma vez; se ainda não "
            "for, registre as palavras dela com registrar_formulacao."
        )
    if passo == "motivo_saida" and botao == "Prefiro não dizer":
        est.registrar_campos(estado, motivo_saida_categoria="nao_disse")
        return _fechar_sessenta(estado)
    return None


async def como_botao(ctx: Contexto, argumentos: dict) -> Efeito:
    """O toque, ou a resposta escrita que vale como ele, na pergunta pendente."""
    estado, botao = ctx.estado, argumentos.get("botao")
    passo = estado.campos_fluxo.get(_PASSO)
    if botao == "Prefiro não":
        est.registrar_campos(estado, resposta_contato="sem_interesse")
        return _fechar(
            estado, [(b, None) for b in textos()["sessenta.prefiro_nao"].bolhas]
        )
    if botao == "Me chama depois":
        est.registrar_campos(estado, _adiou=True)
        return Efeito(
            falas=[(textos()["retomada.quando"].bolhas[0], _botoes("retomada.quando"))]
        )
    if botao == "Vamos retomar" and passo in PERGUNTA_DO_PASSO:
        return _pergunta(estado, passo)
    tocar = _tocar_pos_sessao if estado.etapa == POS_SESSAO else _tocar_sessenta
    efeito = tocar(estado, passo, botao) if passo else None
    if efeito is None:
        return Efeito(
            nota_ao_modelo=f'"{botao}" não responde à pergunta pendente: nada registrado.'
        )
    return efeito


async def registrar_nota(ctx: Contexto, argumentos: dict) -> Efeito:
    """A nota da pergunta de nota pendente (só número inteiro de 1 a 10)."""
    estado, nota = ctx.estado, argumentos.get("nota")
    passo = estado.campos_fluxo.get(_PASSO)
    if passo not in _COM_NOTAS:
        return Efeito(
            nota_ao_modelo="Nenhuma pergunta de nota pendente: nada registrado."
        )
    if not isinstance(nota, int) or isinstance(nota, bool) or not 1 <= nota <= 10:
        return Efeito(
            nota_ao_modelo="Nota não registrada: só vale um número inteiro de 1 a 10. "
            "Sem número, use pular_pergunta."
        )
    campo = {
        "nota_geral": "nota_geral_depois",
        "nota_problema": "nota_problema_depois",
        "nota_nova": "nova_nota_agora",
        "nota_antes": "nova_nota_antes",
    }[passo]
    est.registrar_campos(estado, **{campo: nota})
    if passo == "nota_geral":
        est.registrar_campos(estado, resposta_contato="respondeu")
    return _depois_da_nota(estado, passo)


def _depois_da_nota(estado: EstadoConversa, passo: str) -> Efeito:
    if passo == "nota_geral":
        return _seguir(estado, "nota_geral")
    if passo == "nota_problema":
        return _seguir(estado, "formulacao_antiga")
    if passo == "nota_nova":
        return _pergunta(estado, "nota_antes")
    return _seguir(estado, "mais_importante")


async def pular_pergunta(ctx: Contexto, argumentos: dict) -> Efeito:
    """Ela não respondeu (ou não quis responder) à pergunta pendente: segue sem o dado."""
    estado = ctx.estado
    passo = estado.campos_fluxo.get(_PASSO)
    if passo in _COM_NOTAS:
        return _depois_da_nota(estado, passo)
    if passo in ("problema", "o_que_aconteceu"):
        return _continuar(estado)
    if passo == "continuar":
        return _fechar(
            estado,
            nota="Ela não disse se quer continuar: encerre em uma frase, sem insistir.",
        )
    if passo in ("situacao_B", "situacao_C", "indicacao"):
        return _seguir(estado, "situacao")
    if passo in ("formulacao_antiga", "mais_importante", "o_que_foi"):
        return _seguir(estado, "mais_importante")
    if passo == "motivo_saida":
        return _fechar_sessenta(estado)
    return Efeito(nota_ao_modelo="Nenhuma pergunta pendente neste contato.")


async def registrar_problema(ctx: Contexto, argumentos: dict) -> Efeito:
    estado = ctx.estado
    if estado.campos_fluxo.get(_PASSO) != "o_que_aconteceu":
        return Efeito(
            nota_ao_modelo="Nenhum relato de problema pendente: nada registrado."
        )
    est.registrar_campos(
        estado,
        problema_descricao=argumentos["descricao"],
        problema_atrapalha_agora=bool(argumentos.get("atrapalha")),
    )
    return _continuar(estado)


async def registrar_motivo_saida(ctx: Contexto, argumentos: dict) -> Efeito:
    estado = ctx.estado
    if estado.campos_fluxo.get(_PASSO) != "motivo_saida":
        return Efeito(
            nota_ao_modelo="Nenhum motivo de saída pendente: nada registrado."
        )
    categoria = argumentos.get("categoria")
    est.registrar_campos(
        estado,
        motivo_saida=argumentos["palavras"],
        motivo_saida_categoria=categoria
        if categoria in CATEGORIAS_DE_SAIDA
        else "outro",
    )
    return _fechar_sessenta(estado, modelo_fechou=bool(argumentos.get("ja_fechou")))


async def enviar_formulacao_antiga(ctx: Contexto, argumentos: dict) -> Efeito:
    estado = ctx.estado
    if estado.campos_fluxo.get(_PASSO) != "formulacao_antiga":
        return Efeito(
            nota_ao_modelo="A formulação de antes não está pendente: nada enviado."
        )
    pergunta = _pergunta(estado, "nota_problema")
    return Efeito(falas=[(argumentos["texto"], None), *pergunta.falas])


async def registrar_formulacao(ctx: Contexto, argumentos: dict) -> Efeito:
    """A formulação nova confirmada por escrito ou, na segunda tentativa, as palavras dela."""
    estado = ctx.estado
    if estado.campos_fluxo.get(_PASSO) != "o_que_foi":
        return Efeito(
            nota_ao_modelo="Nenhuma formulação nova pendente: nada registrado."
        )
    est.registrar_campos(estado, nova_formulacao=argumentos["texto"])
    return _pergunta(estado, "nota_nova")


async def outro_assunto(ctx: Contexto, argumentos: dict) -> Efeito:
    """Fecha o contato; quem responde à mensagem é a etapa seguinte (o modo paciente, ou o
    começo da conversa para quem não está em terapia na Allos)."""
    return _fechar(ctx.estado)


_TEXTO = {"type": "string"}

FERRAMENTAS = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque faria na pergunta pendente: os botões dos contatos (Tudo certo, "
            "Teve, sim, Quero continuar, Quero trocar, Continuei, Não continuei, Comecei, Não "
            "comecei, o nome de uma indicação ou Outro lugar, Foi aquilo, Outra coisa, É isso, "
            "Não é bem isso, Prefiro não dizer), mais Me chama depois, Prefiro não e Vamos retomar.",
            {"botao": _TEXTO},
            ("botao",),
        ),
        como_botao,
    ),
    "registrar_nota": Ferramenta(
        schema(
            "registrar_nota",
            "A nota da pergunta pendente, quando ela escreve um número de 1 a 10.",
            {"nota": {"type": "integer", "minimum": 1, "maximum": 10}},
            ("nota",),
        ),
        registrar_nota,
    ),
    "pular_pergunta": Ferramenta(
        schema(
            "pular_pergunta",
            "Ela não respondeu à pergunta pendente (palavras em vez de nota, ou não quis): segue sem o dado.",
            {},
        ),
        pular_pergunta,
    ),
    "registrar_problema": Ferramenta(
        schema(
            "registrar_problema",
            "O problema que ela contou depois da primeira sessão e se ainda atrapalha o atendimento.",
            {"descricao": _TEXTO, "atrapalha": {"type": "boolean"}},
            ("descricao", "atrapalha"),
        ),
        registrar_problema,
    ),
    "registrar_motivo_saida": Ferramenta(
        schema(
            "registrar_motivo_saida",
            "Por que parou a terapia na Allos, com as palavras dela; `ja_fechou` quando você "
            "precisou responder e já fechou, para o fechamento fixo não sair.",
            {
                "palavras": _TEXTO,
                "categoria": {"type": "string", "enum": CATEGORIAS_DE_SAIDA},
                "ja_fechou": {"type": "boolean"},
            },
            ("palavras", "categoria"),
        ),
        registrar_motivo_saida,
    ),
    "enviar_formulacao_antiga": Ferramenta(
        schema(
            "enviar_formulacao_antiga",
            "A formulação da descoberta reescrita no passado; o sistema junta a nota do problema.",
            {"texto": _TEXTO},
            ("texto",),
        ),
        enviar_formulacao_antiga,
    ),
    "confirmar_formulacao": FERRAMENTAS_DESCOBERTA["confirmar_formulacao"],
    "registrar_formulacao": Ferramenta(
        schema(
            "registrar_formulacao",
            "Registra a formulação nova confirmada por escrito ou, depois da segunda tentativa, as palavras dela.",
            {"texto": _TEXTO},
            ("texto",),
        ),
        registrar_formulacao,
    ),
    "outro_assunto": Ferramenta(
        schema(
            "outro_assunto",
            "Ela escreveu sobre algo que este contato não resolve (ou outra coisa, sem ter "
            "respondido nada ao contato): fecha o contato e passa a mensagem adiante.",
            {},
        ),
        outro_assunto,
    ),
    "iniciar_troca": INICIAR_TROCA,
}
