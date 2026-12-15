"""Vaga nas faixas de R$ 200 e R$ 150 e escolha dos horários da lista (etapas 8 e 11).

Funções puras sobre o que as portas de leitura do Hamilton devolvem:
`GET /api/v1/sofia2/terapeutas/perfis/` (`perfis`) e
`GET /api/v1/sofia2/horarios-livres/` (`horarios`), como listas de dicts.

Critérios da pessoa (dicts simples, todas as chaves opcionais), iguais em
`obrigatorio` (elimina quem não cumpre) e `preferencias` (conta a favor):
    {"homem_mulher": "F", "abordagem": "Psicanálise", "presencial": True,
     "publico": ["criança"]}
`publico` é quem será atendido; cumpre quem não tem nenhum deles em "Não atende X".

`disponibilidade` da pessoa: dia da semana do Hamilton (0 = segunda) -> períodos
("manha" antes das 12h, "tarde" das 12h às 18h, "noite" depois); sem ela, vale tudo.
    {0: ["manha"], 2: ["tarde", "noite"]}
"""

from datetime import date, timedelta

CLINICA_ESCOLA = "clinica_escola"
CLINICA_ALLOS = "clinica_allos"
TAGS_DA_FAIXA = {200: ("prioridade",), 150: ("prioridade", "novato")}


def _da_faixa(perfil: dict, faixa: int | None) -> bool:
    return faixa is None or all(perfil[tag] for tag in TAGS_DA_FAIXA[faixa])


def _casos_livres(
    faixa: int, perfis: list[dict], horarios: list[dict], reservas_abertas: int
) -> int:
    """Casos combinados ainda livres dos terapeutas da faixa com horário livre,
    menos as reservas abertas (`tem_vaga` ou `vaga_aberta`, até as 21h do dia seguinte)."""
    com_horario = {h["terapeuta_id"] for h in horarios if h["horarios"]}
    livres = sum(
        max((p["pacientes_max"] or 0) - p["casos_atuais"], 0)
        for p in perfis
        if p["terapeuta_id"] in com_horario and _da_faixa(p, faixa)
    )
    return livres - reservas_abertas


def faixa_tem_vaga(
    faixa: int,
    perfis: list[dict],
    horarios: list[dict],
    fila: int,
    reservas_abertas: int,
) -> bool:
    """Há vaga para quem chega: a faixa não tem fila e sobra caso livre."""
    return fila == 0 and _casos_livres(faixa, perfis, horarios, reservas_abertas) > 0


def vaga_aberta(
    faixa: int,
    perfis: list[dict],
    horarios: list[dict],
    fila: int,
    reservas_abertas: int,
) -> bool:
    """Hora do `vaga_aberta`: há fila e os casos livres cobrem a fila inteira."""
    return fila > 0 and _casos_livres(faixa, perfis, horarios, reservas_abertas) >= fila


def _cumpre(perfil: dict, chave: str, valor) -> bool:
    if chave == "publico":
        recusados = {x.lower() for x in perfil["nao_atende"]}
        return not any(p.lower() in recusados for p in valor)
    if chave == "presencial":
        return perfil["atende_presencial"] or not valor
    return (perfil[chave] or "").lower() == valor.lower()


def _periodo(hora: str) -> str:
    h = int(hora[:2])
    if h < 12:
        return "manha"
    return "tarde" if h < 18 else "noite"


def _serve(perfil: dict, clinica: str, faixa: int | None, obrigatorio: dict) -> bool:
    return (
        _da_faixa(perfil, faixa)
        and (clinica != CLINICA_ALLOS or perfil["atende_clinica_allos"])
        and all(_cumpre(perfil, k, v) for k, v in obrigatorio.items())
    )


def escolher_horarios(
    perfis: list[dict],
    horarios: list[dict],
    *,
    clinica: str,
    faixa: int | None = None,
    obrigatorio: dict | None = None,
    preferencias: dict | None = None,
    disponibilidade: dict | None = None,
    a_partir_de: date | None = None,
    desempate: list[int] | None = None,
    limite: int = 3,
) -> list[dict]:
    """Até `limite` opções {dia_semana, hora_inicio, terapeuta_id, primeira_data},
    nunca duas no mesmo dia e hora, na Ordem da escolha: restrições fortes e faixa
    eliminam; depois a clínica (na clínica-escola, quem atende na Clínica Allos por
    último); preferências; Prioridade antes e Poucos horários por último; a
    impressão da descoberta (`desempate`: ids de terapeuta, o preferido primeiro);
    por fim, o horário mais cedo a partir de `a_partir_de` (sem ela, de segunda).
    `primeira_data` só vem com `a_partir_de`."""
    obrigatorio, preferencias, desempate = (
        obrigatorio or {},
        preferencias or {},
        desempate or [],
    )
    por_id = {p["terapeuta_id"]: p for p in perfis}
    base = a_partir_de.weekday() if a_partir_de else 0
    candidatos = []
    for bloco in horarios:
        perfil = por_id.get(bloco["terapeuta_id"])
        if not perfil or not _serve(perfil, clinica, faixa, obrigatorio):
            continue
        chave_terapeuta = (
            clinica == CLINICA_ESCOLA and perfil["atende_clinica_allos"],
            -sum(_cumpre(perfil, k, v) for k, v in preferencias.items()),
            0 if perfil["prioridade"] else 2 if perfil["poucos_horarios"] else 1,
            desempate.index(perfil["terapeuta_id"])
            if perfil["terapeuta_id"] in desempate
            else len(desempate),
        )
        for h in bloco["horarios"]:
            if disponibilidade and _periodo(
                h["hora_inicio"]
            ) not in disponibilidade.get(h["dia_semana"], ()):
                continue
            dias = (h["dia_semana"] - base) % 7
            candidatos.append(
                (
                    *chave_terapeuta,
                    dias,
                    h["hora_inicio"],
                    perfil["terapeuta_id"],
                    h["dia_semana"],
                )
            )
    opcoes, vistos = [], set()
    for *_, dias, hora, terapeuta_id, dia_semana in sorted(candidatos):
        if (dia_semana, hora) in vistos:
            continue
        vistos.add((dia_semana, hora))
        opcoes.append(
            {
                "dia_semana": dia_semana,
                "hora_inicio": hora,
                "terapeuta_id": terapeuta_id,
                "primeira_data": a_partir_de + timedelta(days=dias)
                if a_partir_de
                else None,
            }
        )
        if len(opcoes) == limite:
            break
    return opcoes
