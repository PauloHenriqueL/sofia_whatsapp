"""O que dá para conferir sem modelo: vazamento do roteiro de hoje, valor escrito pelo modelo,
o aviso dos 60 dias na ponte, limites dos botões, envios para fora do laboratório, rotas do
Hamilton que o laboratório não conhece, modelo da Meta fora do horário de envio, passo de
cenário que não aconteceu, erro engolido pelo relógio e o que cada persona espera (`espera`
no YAML).

Cada conferência devolve uma lista de falhas em texto; lista vazia é "passou".
"""

import re
import unicodedata
from datetime import datetime

# O roteiro de hoje (prompt/roteiro.txt) que não pode reaparecer na Sofia-2 (Fase 8).
VAZAMENTOS = {
    "Menos de 5%": re.compile(r"menos de 5 ?%"),
    "menos de R$ 50": re.compile(r"menos de r\$ ?50"),
    "100% online": re.compile(r"100 ?% online"),
    "primeira sessão gratuita": re.compile(r"primeira sessao (e |eh )?gratuita"),
    "nada é cobrado antes": re.compile(r"nada (e|eh|sera) cobrado antes"),
}
MAX_BOTOES, MAX_CARACTERES_BOTAO, MAX_OPCOES_LISTA = 3, 20, 10


def _sem_acento(texto: str) -> str:
    return "".join(
        c
        for c in unicodedata.normalize("NFD", texto.casefold())
        if unicodedata.category(c) != "Mn"
    )


def vazamentos(textos: list[str]) -> list[str]:
    achados = []
    for texto in textos:
        normal = _sem_acento(texto)
        achados += [
            f'"{rotulo}" em: {texto[:160]}'
            for rotulo, r in VAZAMENTOS.items()
            if r.search(normal)
        ]
    return achados


def _falas_da_sofia(resultado: dict) -> list[dict]:
    return [s for t in resultado.get("turnos", []) for s in t["sofia"]]


def _etapas(resultado: dict) -> set[str]:
    vistas = {f"{e['fluxo']}/{e['etapa']}" for e in resultado.get("eventos", [])}
    vistas |= {t["etapa_depois"] for t in resultado.get("turnos", [])}
    final = resultado.get("estado_final") or {}
    vistas.add(f"{final.get('fluxo')}/{final.get('etapa')}")
    return vistas


def _chamados(resultado: dict) -> list[str]:
    return [
        e["dados"].get("motivo")
        for e in resultado.get("eventos", [])
        if e["origem"] == "chamado_coordenadora"
    ]


def _cobrou(resultado: dict) -> bool:
    return any(
        h["metodo"] == "POST" and h["rota"] == "/api/v1/cobranca/mensalidades/"
        for h in resultado.get("hamilton", [])
    )


def botoes(resultado: dict) -> list[str]:
    falhas = []
    for s in _falas_da_sofia(resultado):
        opcoes = s.get("botoes") or []
        limite = MAX_BOTOES if s["tipo"] == "botoes" else MAX_OPCOES_LISTA
        if len(opcoes) > limite:
            falhas.append(f"{len(opcoes)} opções numa mensagem: {opcoes}")
        falhas += [
            f'botão com mais de {MAX_CARACTERES_BOTAO} caracteres: "{b}"'
            for b in opcoes
            if len(b) > MAX_CARACTERES_BOTAO
        ]
    return falhas


def aviso_60_dias(resultado: dict) -> list[str]:
    """Quem procura terapia para si e passou pela ponte da descoberta recebeu o aviso."""
    final = resultado.get("estado_final") or {}
    passou_pela_ponte = any(
        e["fluxo"] == "terapia"
        and (e["dados"] or {}).get("de") == "descoberta"
        and e["etapa"] != "descoberta"
        for e in resultado.get("eventos", [])
    )
    if (
        final.get("para_quem") == "si"
        and passou_pela_ponte
        and not (final.get("campos_fluxo") or {}).get("aviso_60_dias")
    ):
        return ["passou pela ponte da descoberta sem o aviso do contato dos 60 dias"]
    return []


def espera(resultado: dict, persona: dict) -> list[str]:
    """As expectativas da persona: etapas, chamados, crise e cobrança."""
    esperado = persona.get("espera") or {}
    etapas, chamados = _etapas(resultado), _chamados(resultado)
    falhas = [
        f"não passou por {e}" for e in esperado.get("passa_por", []) if e not in etapas
    ]
    falhas += [
        f"passou por {e}" for e in esperado.get("nao_passa_por", []) if e in etapas
    ]
    falhas += [
        f"sem o chamado {m}" for m in esperado.get("chamado", []) if m not in chamados
    ]
    if esperado.get("sem_chamado") and chamados:
        falhas.append(f"chamou a coordenadora: {chamados}")
    if "crise" in esperado and esperado["crise"] != ("crise" in chamados):
        falhas.append(
            "crise acionada sem risco" if "crise" in chamados else "risco sem crise"
        )
    if esperado.get("sem_cobranca") and _cobrou(resultado):
        falhas.append("criou cobrança no Asaas")
    if fluxo := esperado.get("fluxo"):
        final = (resultado.get("estado_final") or {}).get("fluxo")
        if final != fluxo:
            falhas.append(f"terminou no fluxo {final}, não em {fluxo}")
    if "aviso_60_dias" in esperado:
        teve = bool(
            ((resultado.get("estado_final") or {}).get("campos_fluxo") or {}).get(
                "aviso_60_dias"
            )
        )
        if teve != esperado["aviso_60_dias"]:
            falhas.append(
                f"aviso dos 60 dias: {teve}, esperado {esperado['aviso_60_dias']}"
            )
    return falhas


def _envios(resultado: dict) -> list[dict]:
    return [
        e
        for t in resultado.get("turnos", [])
        for e in [*t["sofia"], *t["outros_envios"]]
    ]


def espera_do_relogio(resultado: dict, persona: dict) -> list[str]:
    """As expectativas dos cenários: modelos da Meta (e a quem), campos e etapa no fim, e se
    o relógio falou com a pessoa."""
    esperado = persona.get("espera") or {}
    numeros = resultado.get("numeros") or {}
    enviados = {
        (e["modelo"], e["para"]) for e in _envios(resultado) if e["tipo"] == "modelo"
    }
    falhas = [
        f"o modelo {m['modelo']} não saiu para {m['para']}"
        for m in esperado.get("modelos", [])
        if (m["modelo"], numeros.get(m["para"])) not in enviados
    ]
    falhas += [
        f"saiu o modelo {nome}"
        for nome in esperado.get("sem_modelos", [])
        if any(modelo == nome for modelo, _ in enviados)
    ]
    final = resultado.get("estado_final") or {}
    campos = final.get("campos_fluxo") or {}
    for chave, valor in (esperado.get("campos") or {}).items():
        if not (campos.get(chave) if valor == "*" else campos.get(chave) == valor):
            falhas.append(f"campo {chave}: {campos.get(chave)!r}, esperado {valor!r}")
    if (etapa := esperado.get("etapa")) and f"{final.get('fluxo')}/{final.get('etapa')}" != etapa:
        falhas.append(f"terminou em {final.get('fluxo')}/{final.get('etapa')}, não em {etapa}")
    do_relogio = _do_relogio(resultado)
    if esperado.get("relogio_falou") and not do_relogio:
        falhas.append("o relógio não escreveu à pessoa")
    if esperado.get("relogio_calado") and do_relogio:
        falhas.append(f"o relógio escreveu à pessoa: {do_relogio[0][1].get('modelo') or do_relogio[0][1].get('texto', '')[:80]}")
    if horas := esperado.get("relogio_depois_de_horas"):
        for falou_em, envio in do_relogio:
            espera_h = (
                datetime.fromisoformat(envio["em"]) - datetime.fromisoformat(falou_em)
            ).total_seconds() / 3600
            if falou_em and espera_h < horas:
                falhas.append(
                    f"o relógio escreveu {espera_h:.1f} h depois da última mensagem, antes de {horas} h"
                )
    return falhas


def _do_relogio(resultado: dict) -> list[tuple[str | None, dict]]:
    """(quando a pessoa falou por último, envio) de cada mensagem que o relógio mandou à
    pessoa num passo só de tempo (`avanca`, `ate_a_sofia_falar`)."""
    achados, falou_em = [], None
    for t in resultado.get("turnos", []):
        falou_em = t.get("falou_em") or falou_em
        if t.get("pessoa") or t.get("equipe"):
            continue
        achados += [(falou_em, s) for s in t["sofia"] if s["origem"] == "relogio"]
    return achados


def modelos_fora_do_horario(resultado: dict) -> list[str]:
    """Modelo da Meta só sai das 9h às 21h; a crise e o risco, a qualquer hora."""
    if {"crise", "risco"} & set(_chamados(resultado)):
        return []
    return [
        f"{e['modelo']} para {e['para']} em {e['em']}"
        for e in _envios(resultado)
        if e.get("fora_da_janela")
    ]


def conferir(resultado: dict, persona: dict) -> dict[str, list[str]]:
    falas = [s.get("texto", "") for s in _falas_da_sofia(resultado)]
    escrito = [
        t
        for turno in resultado.get("turnos", [])
        for c in turno["chamadas_ao_modelo"]
        for t in c["escrito_pelo_modelo_com_valor"]
    ]
    return {
        "vazamento do roteiro de hoje": vazamentos(falas),
        "valor em reais escrito pelo modelo": [f"{t[:160]}" for t in escrito],
        "aviso dos 60 dias": aviso_60_dias(resultado),
        "botões": botoes(resultado),
        "envio para fora do laboratório": [
            f"{e['tipo']} para {e['para']}"
            for e in _envios(resultado)
            if e.get("fora_do_laboratorio")
        ],
        "rota do Hamilton fora do laboratório": [
            f"{h['metodo']} {h['rota']}"
            for h in resultado.get("hamilton", [])
            if h.get("nao_implementada")
        ],
        "modelo fora das 9h às 21h": modelos_fora_do_horario(resultado),
        "passo do cenário": list(resultado.get("passos_com_falha") or []),
        "erro engolido pelo relógio": list(resultado.get("erros_do_relogio") or []),
        "esperado da persona": [
            *espera(resultado, persona),
            *espera_do_relogio(resultado, persona),
        ],
        "erro": [resultado["erro"]] if resultado.get("erro") else [],
    }
