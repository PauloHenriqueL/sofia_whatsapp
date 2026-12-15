"""Fluxo de parceiros (prefeituras, Profectum e outros convênios): fluxos/parceiros/
(especificação e ficha) e contratos.md, "Neuro e parceiros".

A entrada é deste fluxo (reconhecer o parceiro, vínculo, benefício, aviso de parceiros); dali
em diante, as etapas da terapia (descoberta, dados, horário) com as diferenças daqui: sempre
clínica-escola, sem preço da terapia (`enviar_valores` manda `parceiros.valor`), sem
apresentação. Parceiros ativos são as captações do Hamilton com `is_parceria`; o modelo só
escolhe um nome dessa lista, e a parte que a pessoa paga, quando há, é o `vlr_sessao` da
captação. Sem cobrança: o paciente vai ao Hamilton pelo cadastro de lead
(`HamiltonClient.criar_paciente`, tipo parceria, valor zero), porque a porta da Sofia-2
exige mensalidade. Texto fixo ainda não escrito vira nota ao modelo com o que ele precisa ter.
Campos em `estado.campos_fluxo`:
    parceiros_ativos: nomes, só enquanto o parceiro não foi reconhecido
    parceiro, captacao_id, parte (valor mensal da pessoa, ou None)
    vinculo: a declaração ("Declarou ser servidora da Prefeitura de X")
    clinica: sempre a clínica-escola; paciente_hamilton_id; horario_escolhido; marcacao
    _escolha_aviso: o toque em [Pode perguntar] (registro da LGPD, como na terapia)
"""

import hashlib

from app.config import settings
from app.services import captacao
from app.services.hamilton_client import HamiltonError, telefone_do_whatsapp
from app.services.revisao import _sem_acento
from app.sofia2 import aviso_decisao, horario, marcacao_hamilton, pagamento_dados
from app.sofia2 import estado as est
from app.sofia2 import identificacao_descoberta as idd
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema
from app.sofia2.escolha import CLINICA_ESCOLA
from app.sofia2.relogio import agora
from app.sofia2.textos import textos

FLUXO = "parceiros"
ETAPA_INICIAL = "vinculo"
PROMPT = "parceiros/parceiros"
PODE_PERGUNTAR = "Pode perguntar"
_PRECISA_TER = {
    "parceiros.vinculo": "Pergunte, numa frase simples e direta, se a pessoa tem o vínculo "
    "com {parceiro} (na prefeitura, se trabalha na prefeitura), sem presumir o gênero.",
    "parceiros.sem_vinculo": "Diga, com naturalidade, que o benefício é só para quem tem o "
    "vínculo com {parceiro} (não vale para quem só mora na cidade nem para familiares) e que "
    "ela pode fazer terapia na Allos do jeito de sempre. Sem insistir no parceiro.",
    "parceiros.beneficio": "Diga que o atendimento é pelo {parceiro}: online por chamada de "
    "vídeo, sessões semanais de 50 minutos em dia e horário fixos, troca de terapeuta sem "
    "custo se ela não se sentir bem. {quem_paga}",
    "parceiros.aviso": "Diga, curto, que a conversa inicial faz parte do atendimento pelo "
    "parceiro, que o que ela contar serve para escolher quem vai atender, e que nada sensível "
    "ou individual vai para o parceiro: ele recebe só números gerais, sem nome. Quando ela "
    "concordar, registre com como_botao.",
}


def _valores(campos: dict) -> dict:
    parte = campos.get("parte")
    return {
        "parceiro": campos.get("parceiro", ""),
        "valor": parte and f"R$ {float(parte):.2f}".replace(".", ","),
    }


def _quem_paga(campos: dict) -> str:
    if valor := _valores(campos)["valor"]:
        return f"A parte dela é de {valor} por mês (o valor sai por enviar_valores)."
    return "É pago pelo parceiro e não custa nada para ela; não cite valor nenhum."


def _texto(campos: dict, nome: str, botoes=None) -> Efeito:
    """O texto fixo; ainda não escrito, a nota com o que ele precisa ter."""
    if bolhas := textos()[nome].renderizar(_valores(campos)):
        *antes, ultima = bolhas
        return Efeito(falas=[*((b, None) for b in antes), (ultima, botoes)])
    nota = _PRECISA_TER[nome].format(
        parceiro=campos.get("parceiro", "parceiro"), quem_paga=_quem_paga(campos)
    )
    return Efeito(nota_ao_modelo=nota)


def _juntar(*efeitos: Efeito) -> Efeito:
    notas = [e.nota_ao_modelo for e in efeitos if e.nota_ao_modelo]
    return Efeito(
        falas=[f for e in efeitos for f in e.falas],
        nota_ao_modelo=" ".join(notas) or None,
    )


async def _parcerias(ctx: Contexto) -> list[dict]:
    return captacao.parcerias(await ctx.hamilton.listar_captacoes())


def _reconhecer(ctx: Contexto, parceria: dict) -> Efeito:
    est.registrar_campos(
        ctx.estado,
        parceiros_ativos=None,
        parceiro=parceria["nome"],
        captacao_id=captacao._id(parceria),
        parte=captacao.valor_da_origem(parceria),
    )
    efeito = _texto(ctx.estado.campos_fluxo, "parceiros.vinculo")
    efeito.nova_etapa = (FLUXO, ETAPA_INICIAL)
    return efeito


async def entrar(ctx: Contexto) -> Efeito:
    """Parceiro do link (`captacao_id` já no estado) vai direto ao vínculo; senão o modelo
    o reconhece pelo que a pessoa disse, na lista de parceiros ativos."""
    estado = ctx.estado
    estado.para_quem = estado.para_quem or idd.SI
    est.registrar_campos(estado, clinica=CLINICA_ESCOLA)
    try:
        parcerias = await _parcerias(ctx)
    except HamiltonError:
        return Efeito(
            chamar_coordenadora=(
                "outro",
                "chegou por parceiro; a lista de parceiros não carregou",
            )
        )
    do_link = captacao.resolver(estado.campos_fluxo.get("captacao_id"), parcerias)
    if do_link:
        return _reconhecer(ctx, do_link)
    est.registrar_campos(estado, parceiros_ativos=[p["nome"] for p in parcerias])
    return Efeito(
        nova_etapa=(FLUXO, ETAPA_INICIAL),
        nota_ao_modelo="A pessoa disse que vem por um parceiro. Reconheça qual, pelos "
        "parceiros_ativos do estado, e registre com registrar_vinculo; sem saber qual, pergunte.",
    )


async def registrar_vinculo(ctx: Contexto, argumentos: dict) -> Efeito:
    """`registrar_campos` troca o dicionário: os campos são lidos de novo a cada passo."""
    estado = ctx.estado
    nome = argumentos.get("parceiro") or estado.campos_fluxo.get("parceiro")
    if not nome:
        return Efeito(nota_ao_modelo="Nada registrado: falta o parceiro, da lista parceiros_ativos.")
    if nome != estado.campos_fluxo.get("parceiro"):
        try:
            parcerias = await _parcerias(ctx)
        except HamiltonError:
            return Efeito(chamar_coordenadora=("outro", "a lista de parceiros não carregou"))
        parceria = next(
            (p for p in parcerias if _sem_acento(p["nome"]) == _sem_acento(nome)), None
        )
        if parceria is None:
            return Efeito(
                chamar_coordenadora=("outro", f"diz que vem por um parceiro que não está na lista: {nome}")
            )
        efeito = _reconhecer(ctx, parceria)
        if argumentos.get("tem_vinculo") is None:
            return efeito
    vinculo = argumentos.get("tem_vinculo")
    if vinculo is None:
        return Efeito(nota_ao_modelo="Nada registrado: falta saber se ela tem o vínculo.")
    parceiro = estado.campos_fluxo["parceiro"]
    if not vinculo:
        sem = _texto(estado.campos_fluxo, "parceiros.sem_vinculo")
        est.registrar_campos(estado, parceiro=None, captacao_id=None, parte=None, clinica=None)
        venda = aviso_decisao.entrar_no_aviso(estado)
        return Efeito(
            falas=[*sem.falas, *venda.falas],
            nota_ao_modelo=sem.nota_ao_modelo,
            nova_etapa=venda.nova_etapa,
        )
    est.registrar_campos(
        estado, vinculo=argumentos.get("declaracao") or f"Declarou ter vínculo com {parceiro}"
    )
    await est.registrar_evento(
        ctx.session, estado.conversa_id, "ferramenta", FLUXO, estado.etapa, {"parceiro": parceiro}
    )
    aviso_ia = textos()["aviso.ia"].renderizar(
        {"link_detalhes": f"{settings.base_url}/privacidade"}
    )
    efeito = _juntar(
        _texto(estado.campos_fluxo, "parceiros.beneficio"),
        Efeito(falas=[(b, None) for b in aviso_ia]),
        _texto(estado.campos_fluxo, "parceiros.aviso", [(PODE_PERGUNTAR, PODE_PERGUNTAR)]),
    )
    efeito.nova_etapa = "aviso"
    return efeito


async def enviar_valores(ctx: Contexto, argumentos: dict) -> Efeito:
    """`parceiros.valor`; sem o texto, a frase da parte dela (o modelo não escreve valor)."""
    campos = ctx.estado.campos_fluxo
    if bolhas := textos()["parceiros.valor"].renderizar(_valores(campos)):
        return Efeito(falas=[(b, None) for b in bolhas])
    if valor := _valores(campos)["valor"]:
        return Efeito(falas=[(f"A sua parte é de {valor} por mês.", None)])
    return Efeito(
        nota_ao_modelo="Diga, com tranquilidade, que não custa nada para ela, sem citar valor."
    )


async def como_botao_aviso(ctx: Contexto, argumentos: dict) -> Efeito:
    """[Pode perguntar], tocado ou escrito: registra como na terapia e abre a descoberta."""
    if argumentos.get("botao") != PODE_PERGUNTAR:
        return Efeito(nota_ao_modelo="Nada registrado: o único botão é Pode perguntar.")
    aviso = textos()["parceiros.aviso"].bolhas
    est.registrar_campos(
        ctx.estado,
        _escolha_aviso={
            "botao": PODE_PERGUNTAR,
            "em": agora().isoformat(),
            "versao": hashlib.sha256("".join(aviso).encode()).hexdigest()[:12],
            "escrito": argumentos.get("escrito"),
        },
    )
    return Efeito(
        falas=[(textos()["descoberta.nota_geral"].bolhas[0], idd.LISTA_DE_NOTAS)],
        nova_etapa="descoberta",
    )


async def enviar_ponte(ctx: Contexto, argumentos: dict) -> Efeito:
    """A ponte da terapia, mas o passo seguinte é o do parceiro: os dados, sem pagamento."""
    ponte = (await idd.enviar_ponte(ctx, argumentos)).falas[0]
    if ctx.estado.campos_fluxo.get("parte"):
        return Efeito(
            falas=[ponte],
            chamar_coordenadora=(
                "outro",
                "paga uma parte pelo parceiro; a cobrança da parte ainda não existe na Sofia-2",
            ),
        )
    seguinte = pagamento_dados._entrar_nos_dados(ctx.estado, confirmado=False)
    seguinte.falas.insert(0, ponte)
    return seguinte


async def _paciente_id(ctx: Contexto) -> int:
    campos = ctx.estado.campos_fluxo
    if paciente_id := campos.get("paciente_hamilton_id"):
        return paciente_id
    criado = await ctx.hamilton.criar_paciente(
        {
            "nome_completo": campos.get("nome_completo") or ctx.estado.nome,
            "telefone_contato": telefone_do_whatsapp(ctx.conversa.numero_whatsapp),
            "is_parceria": True,
            "captacao_id": campos["captacao_id"],
            "vinculo_parceria": campos["vinculo"],
        }
    )
    est.registrar_campos(ctx.estado, paciente_hamilton_id=criado["pk_paciente"])
    return criado["pk_paciente"]


async def como_botao_horario(ctx: Contexto, argumentos: dict) -> Efeito:
    """O `como_botao` do horário da terapia, sem a mensalidade: cadastra como parceria e marca."""
    rotulo = str(argumentos.get("botao") or "").strip()
    campos = ctx.estado.campos_fluxo
    opcao = next(
        (
            o
            for o in campos.get("_opcoes_horario") or []
            if horario._rotulo(o) == rotulo
        ),
        None,
    )
    if opcao is None:
        return Efeito(
            nota_ao_modelo=f'"{rotulo}" não é um horário da lista: pergunte qual ela prefere.'
        )
    try:
        marcacao = await marcacao_hamilton.marcar(
            ctx.hamilton, await _paciente_id(ctx), opcao
        )
    except marcacao_hamilton.HorarioOcupado:
        efeito = await horario._buscar(
            ctx, {"disponibilidade": campos.get("_disponibilidade_horario") or []}
        )
        efeito.nota_ao_modelo = (
            f"O horário {rotulo} acabou de ser ocupado: diga isso em uma frase. "
            f"{efeito.nota_ao_modelo or ''}"
        ).strip()
        return efeito
    except HamiltonError:
        return Efeito(
            chamar_coordenadora=("outro", "o cadastro ou a marcação no Hamilton falhou")
        )
    est.registrar_campos(ctx.estado, horario_escolhido=opcao, marcacao=marcacao)
    return Efeito(
        falas=horario._reservado(ctx.estado, marcacao, opcao.get("homem_mulher")),
        nova_etapa="marcado",
    )


_VALORES = Ferramenta(
    schema(
        "enviar_valores",
        "Manda quanto ela paga pelo parceiro (o modelo não escreve valor).",
        {},
    ),
    enviar_valores,
)

_DA_DESCOBERTA = {
    **{
        n: f
        for n, f in idd.FERRAMENTAS_DESCOBERTA.items()
        if n != "enviar_mensagem_preco"
    },
    "enviar_valores": _VALORES,
    "enviar_ponte": Ferramenta(
        idd.FERRAMENTAS_DESCOBERTA["enviar_ponte"].schema, enviar_ponte
    ),
}

_DADOS_HORARIO = "terapia/pagamento-dados-horario"

ETAPAS: dict[str, tuple[str, dict[str, Ferramenta]]] = {
    ETAPA_INICIAL: (
        PROMPT,
        {
            "registrar_vinculo": Ferramenta(
                schema(
                    "registrar_vinculo",
                    "O parceiro (um nome de parceiros_ativos, como está lá) e, quando ela "
                    "respondeu, se tem o vínculo, com a declaração.",
                    {
                        "parceiro": {"type": "string"},
                        "tem_vinculo": {"type": "boolean"},
                        "declaracao": {
                            "type": "string",
                            "description": 'ex.: "Declarou ser servidora da Prefeitura de X"',
                        },
                    },
                ),
                registrar_vinculo,
            ),
            "enviar_valores": _VALORES,
        },
    ),
    "aviso": (
        PROMPT,
        {
            "como_botao": Ferramenta(
                schema(
                    "como_botao",
                    "Faz o que o toque em [Pode perguntar] faria, quando ela concorda por escrito.",
                    {
                        "botao": {"type": "string", "enum": [PODE_PERGUNTAR]},
                        "escrito": {
                            "type": "string",
                            "description": "o que ela escreveu",
                        },
                    },
                    ("botao", "escrito"),
                ),
                como_botao_aviso,
            ),
            "enviar_valores": _VALORES,
        },
    ),
    "descoberta": ("terapia/descoberta", _DA_DESCOBERTA),
    "dados": (
        _DADOS_HORARIO,
        {**pagamento_dados.FERRAMENTAS_DADOS, "enviar_valores": _VALORES},
    ),
    "horario": (
        _DADOS_HORARIO,
        {
            "registrar_disponibilidade": horario.FERRAMENTAS[
                "registrar_disponibilidade"
            ],
            "como_botao": Ferramenta(
                horario.FERRAMENTAS["como_botao"].schema, como_botao_horario
            ),
            "enviar_valores": _VALORES,
        },
    ),
    "marcado": (_DADOS_HORARIO, {"enviar_valores": _VALORES}),
}
