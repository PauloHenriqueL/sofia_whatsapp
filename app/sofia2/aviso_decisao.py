"""Etapas 3 (aviso e escolha), 5 (apresentação) e 6 (decisão) da terapia.

A apresentação é texto fixo que termina em [Quero ver as opções]; o toque manda a
decisão (etapa "decisao"). A escolha do aviso, tocada ou escrita, fica em
`campos_fluxo["_escolha_aviso"]` (registro da LGPD: botão, data e hora, versão do texto
e, quando escrita, o que a pessoa escreveu). O link da Google vem de
`link_google_notas` nas configurações (a Allos não tem playlist: a frase dos vídeos sai); sem o link, a
frase sai do texto (fatos 33 e 37).
"""

import hashlib
import re

from app.config import settings
from app.services import config_negocio
from app.sofia2.efeito import Botoes, Contexto, Efeito, Ferramenta, schema
from app.sofia2.escolha import CLINICA_ALLOS, CLINICA_ESCOLA
from app.sofia2.estado import registrar_campos
from app.sofia2.relogio import agora
from app.sofia2.textos import textos

SI = "si"
PODE_PERGUNTAR, SO_PELO_HORARIO, NAO_ENTENDI = (
    "Pode perguntar",
    "Só pelo horário",
    "Não entendi",
)
VER_OPCOES = "Quero ver as opções"
BOTAO_ALLOS, BOTAO_ESCOLA, BOTAO_FORA = (
    "Clínica Allos",
    "Clínica-escola",
    "Opções fora da Allos",
)
CLINICA_DO_BOTAO = {BOTAO_ALLOS: CLINICA_ALLOS, BOTAO_ESCOLA: CLINICA_ESCOLA}
LIMITE_FRASE_DO_TRABALHO = 2
LISTA_DE_NOTAS: Botoes = [(str(n), str(n)) for n in range(1, 11)]
_PARA_OUTRA = {
    "aviso.escolha": (
        ("um pouco sobre você", "um pouco sobre a pessoa que vai fazer terapia"),
        ("quem vai te atender", "quem vai atender"),
    ),
    "aviso.nao_entendi": (
        ("o que te traz", "o que está acontecendo com ela"),
        ("quem vai te atender", "quem vai atender"),
    ),
}
_FRASE_PLAYLIST = re.compile(r"\s*Dá pra ver[^\n]*?\{\{link_playlist\}\}")


def _botoes(nome: str) -> Botoes:
    return [(b, b) for b in textos()[nome].botoes]


def _versao_do_aviso() -> str:
    return hashlib.sha256(textos()["aviso.escolha"].bolhas[0].encode()).hexdigest()[:12]


def _texto_do_aviso(estado, nome: str) -> tuple[str, Botoes]:
    texto = textos()[nome].bolhas[0]
    if estado.para_quem != SI:
        for de, para in _PARA_OUTRA[nome]:
            texto = texto.replace(de, para)
    return texto, _botoes("aviso.escolha")


def entrar_no_aviso(estado) -> Efeito:
    aviso_ia = textos()["aviso.ia"].renderizar(
        {"link_detalhes": f"{settings.base_url}/privacidade"}
    )[0]
    return Efeito(
        falas=[(aviso_ia, None), _texto_do_aviso(estado, "aviso.escolha")],
        nova_etapa=("terapia", "aviso"),
    )


def _apresentacao() -> list[tuple[str, None]]:
    bolha_1, bolha_2 = textos()["apresentacao"].bolhas
    falas = [(bolha_1, None)]
    if link := config_negocio.valor("link_google_notas"):
        falas.append((bolha_2.replace("{{link_google_notas}}", link), None))
    return falas


def _decisao() -> tuple[str, Botoes]:
    texto = textos()["decisao.escolha"].bolhas[0]
    texto = _FRASE_PLAYLIST.sub("", texto)
    return texto, _botoes("decisao.escolha")


def entrar_na_apresentacao() -> Efeito:
    """A apresentação termina em [Quero ver as opções]; a escolha da clínica vem depois do toque."""
    ver = textos()["apresentacao.ver_opcoes"].bolhas[0], _botoes("apresentacao.ver_opcoes")
    return Efeito(falas=[*_apresentacao(), ver], nova_etapa="apresentacao")


async def ver_opcoes(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(falas=[_decisao()], nova_etapa="decisao")


def _preco(nome: str):
    async def enviar(ctx: Contexto, argumentos: dict) -> Efeito:
        return Efeito(falas=[(textos()[nome].bolhas[0], None)])

    return enviar


async def como_botao_aviso(ctx: Contexto, argumentos: dict) -> Efeito:
    """Também o toque: o segundo [Não entendi] passa a vez ao modelo."""
    estado, botao = ctx.estado, argumentos.get("botao")
    if botao == NAO_ENTENDI:
        vezes = estado.campos_fluxo.get("_nao_entendi", 0) + 1
        registrar_campos(estado, _nao_entendi=vezes)
        if vezes == 1:
            return Efeito(falas=[_texto_do_aviso(estado, "aviso.nao_entendi")])
        return Efeito(
            nota_ao_modelo="Segundo toque em [Não entendi]: explique, em uma ou duas frases, "
            "o que acontece em cada opção e devolva a escolha com oferecer_escolha."
        )
    if botao not in (PODE_PERGUNTAR, SO_PELO_HORARIO):
        return Efeito(
            nota_ao_modelo="Nada registrado: o botão é Pode perguntar ou Só pelo horário."
        )
    registrar_campos(
        estado,
        _escolha_aviso={
            "botao": botao,
            "em": agora().isoformat(),
            "versao": _versao_do_aviso(),
            "escrito": argumentos.get("escrito"),
        },
    )
    if botao == SO_PELO_HORARIO:
        return entrar_na_apresentacao()
    falas = (
        [(textos()["descoberta.nota_geral"].bolhas[0], LISTA_DE_NOTAS)]
        if estado.para_quem == SI
        else []
    )
    return Efeito(falas=falas, nova_etapa="descoberta")


async def oferecer_escolha(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(falas=[(argumentos["texto"], _botoes("aviso.escolha"))])


def _fora_da_allos(estado) -> Efeito:
    ouvidas = estado.campos_fluxo.get("_frase_do_trabalho", 0)
    if ouvidas < LIMITE_FRASE_DO_TRABALHO:
        registrar_campos(estado, _frase_do_trabalho=ouvidas + 1)
        nome = "fora.motivo"
    else:
        nome = "fora.motivo_sem_frase"
    return Efeito(falas=[(textos()[nome].bolhas[0], None)], nova_etapa="faixas")


async def como_botao_decisao(ctx: Contexto, argumentos: dict) -> Efeito:
    botao = argumentos.get("botao")
    if botao == BOTAO_FORA:
        return _fora_da_allos(ctx.estado)
    if botao not in CLINICA_DO_BOTAO:
        return Efeito(nota_ao_modelo="Nada registrado: botão fora da decisão.")
    registrar_campos(ctx.estado, clinica=CLINICA_DO_BOTAO[botao])
    return Efeito(nova_etapa="pagamento")


async def passar_as_objecoes(ctx: Contexto, argumentos: dict) -> Efeito:
    return Efeito(nova_etapa="objecoes")


FERRAMENTAS_AVISO = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque faria, quando a pessoa escolhe por escrito.",
            {
                "botao": {"type": "string", "enum": [PODE_PERGUNTAR, SO_PELO_HORARIO]},
                "escrito": {"type": "string", "description": "o que ela escreveu"},
            },
            ("botao", "escrito"),
        ),
        como_botao_aviso,
    ),
    "oferecer_escolha": Ferramenta(
        schema(
            "oferecer_escolha",
            "Envia uma pergunta curta sua com os botões da escolha.",
            {"texto": {"type": "string"}},
            ("texto",),
        ),
        oferecer_escolha,
    ),
    "enviar_mensagem_preco": Ferramenta(
        schema("enviar_mensagem_preco", "Manda a mensagem de preço da terapia.", {}),
        _preco("preco.antes_da_apresentacao"),
    ),
}

FERRAMENTAS_APRESENTACAO = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Manda a escolha da clínica, com os valores: quando a pessoa toca em [Quero ver "
            "as opções], diz que quer ver ou pergunta pelas opções ou pelos valores.",
            {"botao": {"type": "string", "enum": [VER_OPCOES]}},
            ("botao",),
        ),
        ver_opcoes,
    ),
    "enviar_mensagem_preco": Ferramenta(
        schema("enviar_mensagem_preco", "Manda a mensagem de preço da terapia.", {}),
        _preco("preco.na_apresentacao"),
    ),
}

FERRAMENTAS_DECISAO = {
    "como_botao": Ferramenta(
        schema(
            "como_botao",
            "Faz o que o toque faria, quando a pessoa escolhe por escrito.",
            {
                "botao": {
                    "type": "string",
                    "enum": [BOTAO_ALLOS, BOTAO_ESCOLA, BOTAO_FORA],
                }
            },
            ("botao",),
        ),
        como_botao_decisao,
    ),
    "passar_as_objecoes": Ferramenta(
        schema(
            "passar_as_objecoes",
            "A pessoa escreveu uma dúvida ou objeção em vez de escolher: leva às objeções.",
            {},
        ),
        passar_as_objecoes,
    ),
}
