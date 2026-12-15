"""Ferramentas da identificação (núcleo) e da descoberta (terapia): contratos.md, seção 2.

Funções puras sobre o estado: gravam com `registrar_campos` (que mascara CPF) e
devolvem o `Efeito` que o turno aplica. `para_quem` vale "si" (a terapia é para quem
escreve) ou "outra"; `campos_fluxo["paciente"]` é como a Sofia chama o paciente até saber
o nome ("a sua filha"), e o que a descoberta conta dele fica em `sobre_o_paciente`.
"""

from datetime import date

from app.services import config_negocio
from app.sofia2 import estado as est
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, schema
from app.sofia2.relogio import agora
from app.sofia2.textos import textos

SI, OUTRA = "si", "outra"
MAIORIDADE = 18
IDADE_MINIMA_SEM_COORDENADORA = 11
LISTA_DE_NOTAS: Botoes = [(str(n), str(n)) for n in range(1, 11)]
_FLUXO_DO_SERVICO = {"neuro": "neuro", "parceiro": "parceiros"}

_TEXTO = {"type": "string"}
_PEDIDOS_DE_FORA = {
    "destino_estagio": "Estágio e formação",
    "destino_parceria": "Parceria",
    "destino_fornecedor": "Fornecedor",
    "destino_imprensa": "Imprensa",
}
_CRITERIOS = {
    "type": "object",
    "properties": {
        "homem_mulher": {"type": "string", "enum": ["F", "M"]},
        "abordagem": _TEXTO,
        "presencial": {"type": "boolean"},
        "publico": {"type": "array", "items": _TEXTO},
    },
}


def _botoes(nome: str) -> Botoes | None:
    return [(b, b) for b in textos()[nome].botoes] or None


def _fala_fixa(nome: str) -> tuple[str, Botoes | None]:
    return textos()[nome].bolhas[0], _botoes(nome)


def _pedir_disponibilidade(estado) -> Efeito:
    texto = textos()["horario.disponibilidade"]
    fala = (
        texto.bolhas[0]
        if estado.para_quem == SI
        else texto.renderizar({"paciente": estado.campos_fluxo["paciente"]})[1]
    )
    return Efeito(falas=[(fala, None)], nova_etapa="horario")


def _faltam_na_terapia(argumentos: dict) -> list[str]:
    if argumentos.get("para_quem") not in (SI, OUTRA):
        return ["para_quem"]
    campos = ("paciente", "idade") if argumentos["para_quem"] == OUTRA else ("idade",)
    return [c for c in campos if argumentos.get(c) in (None, "")]


async def registrar_identificacao(ctx: Contexto, argumentos: dict) -> Efeito:
    """Terapia segue para a descoberta (com a nota geral, quando é para si).

    ATALHO DE TESTE: o aviso e a escolha ([Pode perguntar] / [Só pelo horário]) ainda não
    existem na Sofia-2, então a terapia pula direto para a descoberta; quem volta sem
    mudança pula a apresentação (que também não existe) e vai ao horário. Neuro e
    parceiro vão à etapa "entrar" do seu fluxo, que o turno resolve com o `entrar` dele.
    """
    estado = ctx.estado
    servico = argumentos["servico"]
    estado.nome = argumentos["nome"]
    if servico != "terapia":
        return Efeito(nova_etapa=(_FLUXO_DO_SERVICO[servico], "entrar"))
    if argumentos.get("idade") is None and argumentos.get("para_quem") == estado.para_quem:
        argumentos = {**argumentos, "idade": estado.idade}  # quem volta já disse a idade
    if faltam := _faltam_na_terapia(argumentos):
        return Efeito(nota_ao_modelo=f"Nada registrado: falta {', '.join(faltam)}.")
    estado.para_quem = argumentos["para_quem"]
    estado.idade = argumentos["idade"]
    if estado.para_quem == SI and estado.idade < MAIORIDADE:
        est.registrar_campos(estado, menor_de_idade=True)
        estado.nao_vai_seguir_em = agora()
        return Efeito(
            nota_ao_modelo="Menor de idade procurando para si: a venda não segue. Peça, com "
            "gentileza, que um responsável entre em contato."
        )
    if estado.para_quem == OUTRA:
        est.registrar_campos(estado, paciente=argumentos["paciente"])
        if estado.idade < IDADE_MINIMA_SEM_COORDENADORA:
            if estado.na_coordenadora_desde is None:
                return Efeito(chamar_coordenadora=("menor_11", str(estado.idade)))
            return Efeito()
    if argumentos.get("mudou") is False:
        return _pedir_disponibilidade(estado)
    falas = (
        [(textos()["descoberta.nota_geral"].bolhas[0], LISTA_DE_NOTAS)]
        if estado.para_quem == SI
        else []
    )
    return Efeito(falas=falas, nova_etapa=("terapia", "descoberta"))


async def enviar_opcoes(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(falas=[_fala_fixa("identificacao.opcoes")])


async def enviar_mensagem_preco(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(falas=[_fala_fixa("preco.antes_da_apresentacao")])


async def registrar_descoberta(ctx: Contexto, argumentos: dict) -> Efeito:
    """Grava só o que veio; `obrigatorio` e `preferencias` somam ao que já havia."""
    campos = {k: v for k, v in argumentos.items() if v not in (None, "", [], {})}
    if "comeca_a_partir_de" in campos:
        try:
            date.fromisoformat(campos["comeca_a_partir_de"])
        except ValueError:
            return Efeito(
                nota_ao_modelo="Nada registrado: comeca_a_partir_de precisa ser uma data "
                "no formato AAAA-MM-DD."
            )
    for chave in ("obrigatorio", "preferencias"):
        if chave in campos:
            campos[chave] = {**ctx.estado.campos_fluxo.get(chave, {}), **campos[chave]}
    if "paciente" in campos:
        campos["sobre_o_paciente"] = campos.pop("paciente")
    est.registrar_campos(ctx.estado, **campos)
    return Efeito()


async def registrar_nota(ctx: Contexto, argumentos: dict) -> Efeito:
    nota, qual = argumentos.get("nota"), argumentos.get("qual")
    if (
        qual not in ("geral", "problema")
        or not isinstance(nota, int)
        or isinstance(nota, bool)
        or not 1 <= nota <= 10
    ):
        return Efeito(
            nota_ao_modelo="Nota não registrada: só vale um número inteiro de 1 a 10, "
            "geral ou problema. Siga sem a nota."
        )
    est.registrar_campos(ctx.estado, **{f"nota_{qual}_antes": nota})
    return Efeito()


async def confirmar_formulacao(ctx: Contexto, argumentos: dict) -> Efeito:
    """Guarda o texto para o toque em [É isso] registrar, e conta as tentativas."""
    texto = argumentos["texto"]
    est.registrar_campos(
        ctx.estado,
        _formulacao_proposta=texto,
        _formulacoes_enviadas=ctx.estado.campos_fluxo.get("_formulacoes_enviadas", 0)
        + 1,
    )
    return Efeito(falas=[(texto, _botoes("descoberta.formulacao"))])


async def registrar_formulacao(ctx: Contexto, argumentos: dict) -> Efeito:
    estado = ctx.estado
    est.registrar_campos(
        estado, formulacao=argumentos["texto"], formulacao_status=argumentos["status"]
    )
    if estado.para_quem == SI:
        return Efeito(
            falas=[(textos()["descoberta.nota_problema"].bolhas[0], LISTA_DE_NOTAS)]
        )
    return Efeito(
        nota_ao_modelo="Formulação registrada. Escreva a ponte (enviar_ponte)."
    )


async def enviar_ponte(ctx: Contexto, argumentos: dict) -> Efeito:
    """Ponte fixa e única (`descoberta.ponte`); o turno troca o horário pela apresentação.
    Para quem escreve, marca o contato dos 60 dias (`aviso_60_dias`, `data_descoberta`)."""
    estado = ctx.estado
    if estado.para_quem == SI:
        est.registrar_campos(
            estado, aviso_60_dias=True, data_descoberta=agora().date().isoformat()
        )
    seguinte = _pedir_disponibilidade(estado)
    seguinte.falas.insert(0, _fala_fixa("descoberta.ponte"))
    return seguinte


FERRAMENTAS_IDENTIFICACAO = {
    "registrar_identificacao": Ferramenta(
        schema(
            "registrar_identificacao",
            "O que a pessoa procura, para quem e como se chama; leva a conversa ao fluxo.",
            {
                "servico": {"type": "string", "enum": ["terapia", "neuro", "parceiro"]},
                "para_quem": {"type": "string", "enum": [SI, OUTRA]},
                "nome": _TEXTO,
                "paciente": {
                    "type": "string",
                    "description": 'terapia para outra pessoa: como chamá-lo, com o possessivo ("a sua filha")',
                },
                "idade": {
                    "type": "integer",
                    "description": "terapia para si: a idade de quem escreve; para outra pessoa: a idade dela",
                },
                "mudou": {
                    "type": "boolean",
                    "description": "só para quem volta depois de um fechamento: se o que a traz mudou",
                },
            },
            ("servico", "nome"),
        ),
        registrar_identificacao,
    ),
    "enviar_opcoes": Ferramenta(
        schema("enviar_opcoes", "Manda as opções de atendimento, com os botões.", {}),
        enviar_opcoes,
    ),
    "enviar_mensagem_preco": Ferramenta(
        schema("enviar_mensagem_preco", "Manda a mensagem de preço da terapia.", {}),
        enviar_mensagem_preco,
    ),
}

FERRAMENTAS_DESCOBERTA = {
    "registrar_descoberta": Ferramenta(
        schema(
            "registrar_descoberta",
            "Atualiza o registro da descoberta, curto e sem rótulo clínico; manda só o que mudou.",
            {
                "motivo": _TEXTO,
                "terapia_anterior": _TEXTO,
                "obrigatorio": {**_CRITERIOS, "description": "o que ela faz questão"},
                "comeca_a_partir_de": {
                    "type": "string",
                    "description": "data AAAA-MM-DD",
                },
                "preferencias": {**_CRITERIOS, "description": "o que seria bom"},
                "paciente": {
                    "type": "string",
                    "description": "quando fala por outra pessoa: quem é, a idade e se sabe e topa",
                },
                "sinais": {
                    "type": "array",
                    "items": _TEXTO,
                    "description": "a lista completa",
                },
            },
        ),
        registrar_descoberta,
    ),
    "registrar_nota": Ferramenta(
        schema(
            "registrar_nota",
            "A nota que ela escreveu como número de 1 a 10.",
            {
                "nota": {"type": "integer", "minimum": 1, "maximum": 10},
                "qual": {"type": "string", "enum": ["geral", "problema"]},
            },
            ("nota", "qual"),
        ),
        registrar_nota,
    ),
    "confirmar_formulacao": Ferramenta(
        schema(
            "confirmar_formulacao",
            "Envia a formulação com os botões [É isso] [Não é bem isso].",
            {"texto": _TEXTO},
            ("texto",),
        ),
        confirmar_formulacao,
    ),
    "registrar_formulacao": Ferramenta(
        schema(
            "registrar_formulacao",
            "Registra a formulação confirmada por escrito ou, depois da segunda tentativa, as palavras dela.",
            {
                "texto": _TEXTO,
                "status": {
                    "type": "string",
                    "enum": [
                        "confirmada_primeira",
                        "confirmada_segunda",
                        "palavras_da_pessoa",
                    ],
                },
            },
            ("texto", "status"),
        ),
        registrar_formulacao,
    ),
    "enviar_mensagem_preco": FERRAMENTAS_IDENTIFICACAO["enviar_mensagem_preco"],
    "enviar_ponte": Ferramenta(
        schema(
            "enviar_ponte",
            "Fecha a descoberta: o sistema manda a ponte fixa e a apresentação.",
            {},
        ),
        enviar_ponte,
    ),
}


def destinos_de_quem_nao_procura() -> str:
    """O destino de cada pedido de quem não procura atendimento, do painel; vazio é a coordenadora."""
    linhas = [
        f"- {pedido}: {config_negocio.valor(chave) or 'sem destino (chame a coordenadora)'}"
        for chave, pedido in _PEDIDOS_DE_FORA.items()
    ]
    return "## Destinos de quem não procura atendimento\n\n" + "\n".join(linhas)
