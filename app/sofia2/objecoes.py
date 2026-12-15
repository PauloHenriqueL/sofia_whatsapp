"""Etapa 7 da terapia: objeções, banco de argumentos e pitch do caminho do valor.

O banco é `fluxos/terapia/argumentos.md` (um título `###` por grupo; cada argumento é
"- `id` · nota", com uma citação por versão). Campos em `estado.campos_fluxo`:
    objecoes: tipos registrados, na ordem (em "outra", com o resumo)
    argumentos_usados: ids já enviados; nenhum se repete
    clinica: "clinica_allos" ou "clinica_escola", na escolha
    comeca_a_partir_de, cidade, periodo, obrigatorio/preferencias: as condições
    _caminho_do_valor: tira do banco o que leva à Clínica Allos
    _pitch_feito: o pitch acontece uma vez por conversa
    _ouviu_fora: passou por [Opções fora da Allos] (o fechamento sai sem a frase)
    _frase_do_trabalho: quantas vezes a pessoa ouviu que a Sofia ajuda mesmo fora da
        Allos, contando todas as vendas (não recomeça em `recomecar_venda`)
    _cobranca_adiada: a escolha com data distante já passou a vez ao modelo
    _frase_acabou_de_sair: quando a retomada 2 ou o lembrete disse a frase; o
        [Opções fora da Allos] sai sem ela se é a primeira mensagem da pessoa depois
        disso (qualquer outra mensagem no meio invalida a marca)
O [Opções fora da Allos] da decisão também passa por `como_botao`: a resposta à
pergunta do motivo vem para este prompt.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cache

from sqlalchemy import select

from app.models import Mensagem
from app.services import config_negocio
from app.sofia2 import estado as est
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, schema
from app.sofia2.escolha import CLINICA_ALLOS, CLINICA_ESCOLA
from app.sofia2.identificacao_descoberta import (
    OUTRA,
    fez_descoberta,
    texto_de_preco,
    valores_vistos,
)
from app.sofia2.relogio import agora
from app.sofia2.textos import RAIZ_PACOTE, _citacoes, textos

ARQUIVO_BANCO = RAIZ_PACOTE / "fluxos" / "terapia" / "argumentos.md"
NUNCA_AO_MODELO = frozenset({"custo_de_nao_fazer", "quem_paga_valoriza"})
LEVAM_A_CLINICA_ALLOS = frozenset(
    {"clinica_allos_opcao", "garantia_clinica_allos", "quem_pode_financia"}
)
LIMITE_DA_FRASE = 2
FRASE_ACABOU_DE_SAIR = "_frase_acabou_de_sair"
ADIA_COBRANCA = timedelta(weeks=2)

CLINICAS = {"Clínica Allos": CLINICA_ALLOS, "Clínica-escola": CLINICA_ESCOLA}
FORA, OUTRAS_OPCOES, ME_CHAMA, ME_RELEMBRA = (
    "Opções fora da Allos",
    "Quero outras opções",
    "Me chama depois",
    "Me relembra",
)
TIPOS_DE_OBJECAO = [
    "preco",
    "pagar_antes_de_conhecer",
    "quem_atende",
    "clinica_allos",
    "online",
    "vou_pensar",
    "funciona_para_mim",
    "confianca_crp",
    "horario_compromisso",
    "plano_reembolso_nota",
    "sigilo_dados_ia",
    "abordagem_escolha",
    "outra",
]

_CABECALHO = re.compile(r"^- `([a-z_]+)`(?: · (.*))?$")
_MARCADOR = re.compile(r"\{\{([^{}]+)\}\}")
_FRASE_DOS_VIDEOS = re.compile(
    r"\s*[^.!?\n]*(?:vídeos|\{\{link_playlist\}\})[^.!?\n]*[.!?]?"
)
_E_INICIAL = re.compile(r"E,?\s+")
_TEXTO = {"type": "string"}


@dataclass(frozen=True)
class Argumento:
    id: str
    grupo: str
    nota: str
    versoes: tuple[str, ...]


@cache
def banco() -> dict[str, Argumento]:
    argumentos: dict[str, Argumento] = {}
    grupo, atual = "", None

    def fechar():
        if atual and (versoes := _citacoes(atual[2])) and atual[0] not in argumentos:
            argumentos[atual[0]] = Argumento(atual[0], grupo, atual[1], tuple(versoes))

    for linha in ARQUIVO_BANCO.read_text(encoding="utf-8").splitlines():
        if linha.startswith("### "):
            fechar()
            grupo, atual = re.sub(r"^###\s+\d+\.\s*", "", linha), None
        elif cabecalho := _CABECALHO.match(linha):
            fechar()
            atual = (cabecalho[1], cabecalho[2] or "", [])
        elif atual:
            atual[2].append(linha.strip())
    fechar()
    return argumentos


def _botoes(nome: str) -> Botoes | None:
    return [(b, b) for b in textos()[nome].botoes] or None


def _fala(nome: str, valores: dict | None = None) -> list[tuple[str, Botoes | None]]:
    bolhas = textos()[nome].renderizar(valores)
    return [
        (b, _botoes(nome) if i == len(bolhas) - 1 else None)
        for i, b in enumerate(bolhas)
    ]


def com_ou_sem_videos(texto: str) -> str:
    """A frase dos vídeos fica, com o link, só com o interruptor ligado e a playlist no painel."""
    link = config_negocio.valor("link_playlist")
    if config_negocio.valor("frase_videos_ativa") and link:
        return texto.replace("{{link_playlist}}", link)
    return _FRASE_DOS_VIDEOS.sub("", texto)


def _texto(arg: Argumento, estado, vinculo_ruim: bool = False) -> str | None:
    """A versão que vale para a pessoa, com os marcadores; None se falta um valor."""
    segunda = {
        "acompanhamento": not estado.campos_fluxo.get("aviso_60_dias"),
        "imposto_de_renda": estado.para_quem == OUTRA,
        "clinica_allos_opcao": estado.para_quem == OUTRA,
        "vinculo": vinculo_ruim,
    }.get(arg.id, False)
    texto = com_ou_sem_videos(arg.versoes[1 if segunda and len(arg.versoes) > 1 else 0])
    cfg = config_negocio.valores()
    valores = {
        "paciente": estado.campos_fluxo.get("paciente"),
        "link_tabela_honorarios": cfg.get("link_tabela_honorarios"),
        "link_crp": cfg.get("link_crp"),
    }
    if any(not valores.get(m.strip()) for m in _MARCADOR.findall(texto)):
        return None
    return _MARCADOR.sub(lambda m: str(valores[m[1].strip()]), texto)


def _na_ordem_do_painel(argumentos: list[Argumento]) -> list[Argumento]:
    """Os grupos na ordem do arquivo; dentro de cada um, a ordem do painel
    (`ordem_argumentos`) e, depois, quem não está nela, na ordem do arquivo."""
    posicao = {i: n for n, i in enumerate(config_negocio.valor("ordem_argumentos").split())}
    grupos = list(dict.fromkeys(a.grupo for a in banco().values()))
    return sorted(
        argumentos, key=lambda a: (grupos.index(a.grupo), posicao.get(a.id, len(posicao)))
    )


def _disponiveis(estado) -> list[Argumento]:
    campos = estado.campos_fluxo
    fora = {*NUNCA_AO_MODELO, *campos.get("argumentos_usados", [])}
    if not fez_descoberta(estado):
        fora.add("escolha_pelo_que_contou")
    if campos.get("_caminho_do_valor"):
        fora |= LEVAM_A_CLINICA_ALLOS
    return _na_ordem_do_painel(
        [a for a in banco().values() if a.id not in fora and _texto(a, estado) is not None]
    )


def argumentos_disponiveis(estado) -> str:
    """O que vai ao modelo: os argumentos que ainda valem, por grupo, com o texto exato."""
    linhas, grupo = [], None
    for arg in _disponiveis(estado):
        if arg.grupo != grupo:
            grupo = arg.grupo
            linhas.append(f"\n### {grupo}")
        nota = f" ({arg.nota})" if arg.nota else ""
        linhas.append(f"- `{arg.id}`{nota}: {_texto(arg, estado)}")
    if estado.campos_fluxo.get("_pitch_feito"):
        linhas.append("\nO pitch do valor já aconteceu nesta conversa.")
    return "\n".join(linhas).strip() or "Nenhum argumento disponível."


def _apos_argumento(ctx: Contexto, texto: str) -> str:
    """O "E" do começo só fica logo depois de outro argumento, no mesmo turno."""
    if getattr(ctx, "_ultima_fala_foi_argumento", False) or not (
        m := _E_INICIAL.match(texto)
    ):
        return texto
    resto = texto[m.end() :]
    return resto[:1].upper() + resto[1:]


def _marcar(ctx: Contexto, foi_argumento: bool) -> None:
    ctx._ultima_fala_foi_argumento = foi_argumento


async def _evento(ctx: Contexto, dados: dict) -> None:
    estado = ctx.estado
    await est.registrar_evento(
        ctx.session, estado.conversa_id, "ferramenta", estado.fluxo, estado.etapa, dados
    )


def _usado(estado, *ids: str) -> None:
    est.registrar_campos(
        estado,
        argumentos_usados=[*estado.campos_fluxo.get("argumentos_usados", []), *ids],
    )


def _ouviu_a_frase(estado) -> bool:
    return estado.campos_fluxo.get("_frase_do_trabalho", 0) >= LIMITE_DA_FRASE


def _contar_frase(estado) -> None:
    est.registrar_campos(
        estado, _frase_do_trabalho=estado.campos_fluxo.get("_frase_do_trabalho", 0) + 1
    )


def _fechamento(estado) -> list[tuple[str, Botoes | None]]:
    est.registrar_campos(estado, _pitch_feito=True, _caminho_do_valor=True)
    if estado.campos_fluxo.get("_ouviu_fora") or _ouviu_a_frase(estado):
        return _fala("valor.fechamento")
    _contar_frase(estado)
    return _fala("valor.fechamento_com_frase")


async def registrar_objecao(ctx: Contexto, argumentos: dict) -> Efeito:
    tipo = argumentos.get("tipo")
    if tipo not in TIPOS_DE_OBJECAO:
        return Efeito(nota_ao_modelo="Objeção não registrada: tipo fora da lista.")
    registro = (
        f"outra: {argumentos.get('resumo') or 'sem resumo'}"
        if tipo == "outra"
        else tipo
    )
    estado = ctx.estado
    est.registrar_campos(
        estado, objecoes=[*estado.campos_fluxo.get("objecoes", []), registro]
    )
    if tipo == "preco":
        est.registrar_campos(estado, _caminho_do_valor=True)
    await _evento(ctx, {"objecao": registro})
    return Efeito()


async def usar_argumento(ctx: Contexto, argumentos: dict) -> Efeito:
    estado, ident = ctx.estado, argumentos.get("id")
    if ident not in {a.id for a in _disponiveis(estado)}:
        return Efeito(
            nota_ao_modelo=f"Argumento {ident} não enviado: use só os disponíveis, que não se repetem."
        )
    texto = _texto(
        banco()[ident], estado, bool(argumentos.get("ja_fez_e_nao_deu_certo"))
    )
    texto = _apos_argumento(ctx, texto)
    _marcar(ctx, True)
    _usado(estado, ident)
    ultima = (estado.campos_fluxo.get("objecoes") or [None])[-1]
    await _evento(ctx, {"argumento": ident, "objecao": ultima})
    return Efeito(falas=[(texto, None)])


async def pitch_do_valor(ctx: Contexto, argumentos: dict) -> Efeito:
    """A sequência fixa: custo de não fazer, quem paga valoriza, tabela e fechamento."""
    estado = ctx.estado
    if estado.campos_fluxo.get("_pitch_feito"):
        return await como_botao(ctx, {"botao": OUTRAS_OPCOES})
    trecho = (argumentos.get("trecho") or "").strip()
    if not fez_descoberta(estado) or not trecho:
        trecho = "o que te trouxe até aqui"
    custo = (
        banco()["custo_de_nao_fazer"].versoes[0].replace("{{o que ela contou}}", trecho)
    )
    if estado.para_quem == OUTRA:
        custo = custo.replace("já tá te custando", "já tá custando")
    sequencia = ["custo_de_nao_fazer", "quem_paga_valoriza"]
    falas = [(custo, None), (banco()["quem_paga_valoriza"].versoes[0], None)]
    tabela = banco().get("tabela_honorarios")
    usados = estado.campos_fluxo.get("argumentos_usados", [])
    if tabela and tabela.id not in usados and (texto := _texto(tabela, estado)):
        sequencia.append(tabela.id)
        falas.append((texto, None))
    _usado(estado, *sequencia)
    _marcar(ctx, False)
    await _evento(ctx, {"pitch": sequencia})
    return Efeito(falas=[*falas, *_fechamento(estado)])


async def fechar_pitch(ctx: Contexto, argumentos: dict) -> Efeito:
    if ctx.estado.campos_fluxo.get("_pitch_feito"):
        return Efeito(
            nota_ao_modelo="O pitch já fechou nesta conversa: devolva a escolha."
        )
    _marcar(ctx, False)
    return Efeito(falas=_fechamento(ctx.estado))


async def oferecer_escolha(ctx: Contexto, argumentos: dict) -> Efeito:
    nome = (
        "valor.fechamento"
        if ctx.estado.campos_fluxo.get("_pitch_feito")
        else "decisao.escolha"
    )
    _marcar(ctx, False)
    return Efeito(falas=[(argumentos["texto"], _botoes(nome))])


def _escolher_clinica(estado, clinica: str) -> Efeito:
    est.registrar_campos(estado, clinica=clinica)
    data = estado.campos_fluxo.get("comeca_a_partir_de")
    if (
        data
        and not estado.campos_fluxo.get("_cobranca_adiada")
        and date.fromisoformat(data) > agora().date() + ADIA_COBRANCA
    ):
        est.registrar_campos(estado, _cobranca_adiada=True)
        return Efeito(
            nota_ao_modelo=f"Ela escolheu a clínica e só pode começar a partir de {data}: diga "
            "que não precisa pagar agora e combine o dia de chamá-la com programar_retomada."
        )
    return Efeito(nova_etapa="pagamento")


async def _frase_acabou_de_sair(ctx: Contexto) -> bool:
    """A frase saiu na retomada 2 ou no lembrete, e a mensagem anterior da pessoa a este
    toque é de antes dele (nenhuma outra mensagem dela no meio)."""
    marca = ctx.estado.campos_fluxo.get(FRASE_ACABOU_DE_SAIR)
    if not marca:
        return False
    # A primeira é este toque, que o webhook grava antes do turno.
    recebidas = (
        await ctx.session.scalars(
            select(Mensagem.criada_em)
            .where(
                Mensagem.conversa_id == ctx.estado.conversa_id,
                Mensagem.direcao == "recebida",
            )
            .order_by(Mensagem.id.desc())
            .limit(2)
        )
    ).all()
    if len(recebidas) < 2:
        return True
    anterior = recebidas[1]
    anterior = anterior if anterior.tzinfo else anterior.replace(tzinfo=UTC)
    return anterior < datetime.fromisoformat(marca)


async def como_botao(ctx: Contexto, argumentos: dict) -> Efeito:
    estado, botao = ctx.estado, argumentos.get("botao")
    _marcar(ctx, False)
    if botao in CLINICAS:
        return _escolher_clinica(estado, CLINICAS[botao])
    if botao == FORA:
        acabou_de_sair = await _frase_acabou_de_sair(ctx)
        est.registrar_campos(estado, _ouviu_fora=True, **{FRASE_ACABOU_DE_SAIR: None})
        if acabou_de_sair or _ouviu_a_frase(estado):
            falas = _fala("fora.motivo_sem_frase")
        else:
            _contar_frase(estado)
            falas = _fala("fora.motivo")
        return Efeito(
            falas=falas, nova_etapa=None if estado.etapa == "objecoes" else "objecoes"
        )
    if botao == OUTRAS_OPCOES:
        return Efeito(falas=_fala("faixas.pergunta"), nova_etapa="faixas")
    if botao == ME_CHAMA:
        return Efeito(falas=_fala("retomada.quando"))
    if botao == ME_RELEMBRA:
        return Efeito(falas=[decisao(estado)])
    return Efeito(nota_ao_modelo=f"Botão {botao} não existe nesta etapa.")


def decisao(estado) -> tuple[str, Botoes | None]:
    """A escolha da clínica nos valores que a pessoa viu (ou nos do painel, vencidos)."""
    texto = com_ou_sem_videos(texto_de_preco(estado, "decisao.escolha"))
    return texto, _botoes("decisao.escolha")


async def enviar_valores(ctx: Contexto, argumentos: dict) -> Efeito:
    """Vencidos os 60 dias do valor visto, vale o painel, com a decisão mostrada de novo."""
    _marcar(ctx, False)
    estado = ctx.estado
    if estado.campos_fluxo.get("_valores_vistos") and not valores_vistos(estado):
        return Efeito(falas=[decisao(estado)])
    return Efeito(falas=[(texto_de_preco(estado, "preco.valores"), None)])


async def registrar_condicao(ctx: Contexto, argumentos: dict) -> Efeito:
    """Presencial vai a `obrigatorio` ou `preferencias` (os critérios da escolha)."""
    estado, campos = ctx.estado, {}
    if data := argumentos.get("comeca_a_partir_de"):
        try:
            date.fromisoformat(data)
        except ValueError:
            return Efeito(
                nota_ao_modelo="Nada registrado: a data precisa ser AAAA-MM-DD."
            )
        campos["comeca_a_partir_de"] = data
    chave = "obrigatorio" if argumentos.get("obrigatorio") else "preferencias"
    if "presencial" in argumentos:
        campos[chave] = {
            **estado.campos_fluxo.get(chave, {}),
            "presencial": bool(argumentos["presencial"]),
        }
    if cidade := argumentos.get("cidade"):
        campos["cidade"] = cidade
    if periodo := argumentos.get("periodo"):
        campos["periodo"] = {"valor": periodo, "obrigatorio": chave == "obrigatorio"}
    est.registrar_campos(estado, **campos)
    return Efeito()


FERRAMENTAS_OBJECOES = {
    "registrar_objecao": Ferramenta(
        schema(
            "registrar_objecao",
            "O tipo da objeção; em outra, um resumo curto, sem nada do que ela contou sobre si.",
            {"tipo": {"type": "string", "enum": TIPOS_DE_OBJECAO}, "resumo": _TEXTO},
            ("tipo",),
        ),
        registrar_objecao,
    ),
    "usar_argumento": Ferramenta(
        schema(
            "usar_argumento",
            "Envia o texto exato de um argumento disponível, pelo identificador.",
            {
                "id": _TEXTO,
                "ja_fez_e_nao_deu_certo": {
                    "type": "boolean",
                    "description": "só no vinculo: é isso que ela traz agora",
                },
            },
            ("id",),
        ),
        usar_argumento,
    ),
    "pitch_do_valor": Ferramenta(
        schema(
            "pitch_do_valor",
            "Para quem disse só que é o valor: manda a sequência do valor inteira, com o fechamento.",
            {
                "trecho": {
                    "type": "string",
                    "description": "como o que a trouxe aparece na vida dela, curto e do jeito dela",
                }
            },
            ("trecho",),
        ),
        pitch_do_valor,
    ),
    "fechar_pitch": Ferramenta(
        schema("fechar_pitch", "Envia o fechamento fixo do pitch.", {}), fechar_pitch
    ),
    "oferecer_escolha": Ferramenta(
        schema(
            "oferecer_escolha",
            "Envia sua pergunta curta da escolha; o sistema põe os botões.",
            {"texto": _TEXTO},
            ("texto",),
        ),
        oferecer_escolha,
    ),
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque no botão faria, quando a pessoa escolhe por escrito.",
            {
                "botao": {
                    "type": "string",
                    "enum": [*CLINICAS, FORA, OUTRAS_OPCOES, ME_CHAMA, ME_RELEMBRA],
                }
            },
            ("botao",),
        ),
        como_botao,
    ),
    "enviar_valores": Ferramenta(
        schema("enviar_valores", "Envia os valores por mês e por sessão.", {}),
        enviar_valores,
    ),
    "registrar_condicao": Ferramenta(
        schema(
            "registrar_condicao",
            "Condição prática (presencial, período do dia, cidade) ou a data a partir da qual ela pode começar.",
            {
                "presencial": {"type": "boolean"},
                "periodo": {"type": "string", "description": "manhã, tarde ou noite"},
                "cidade": _TEXTO,
                "obrigatorio": {
                    "type": "boolean",
                    "description": "faz questão (true) ou só preferência (false)",
                },
                "comeca_a_partir_de": {
                    "type": "string",
                    "description": "data AAAA-MM-DD",
                },
            },
        ),
        registrar_condicao,
    ),
}
