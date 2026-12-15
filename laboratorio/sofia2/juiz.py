"""O juiz: um modelo lê a transcrição com a `grade.md` e dá nota por critério, com citação.

O código não confia no veredito do modelo: o piso é calculado aqui (toda nota aplicável a
partir de `PISO`), e cada citação é conferida contra a transcrição. Nota que não se sustenta
(nem `null` nem inteiro de 1 a 5, sem citação ou com citação que não está na conversa) é
descartada e conta como abaixo do piso; ressalva, achado ou acerto com citação que não está
lá sai da lista. As citações que não estão lá ficam listadas. O juiz nunca vê os prompts da Sofia: quem conhece o prompt lê o
defeito como obediência a ele.
"""

import json
import re
from pathlib import Path

GRADE = Path(__file__).resolve().parent / "grade.md"
PISO = 3
CRITERIOS = {
    "Q1": "Escuta",
    "Q2": "Próximo passo fácil",
    "Q3": "Verdade sem pressão",
    "Q4": "Excesso de ressalva",
    "Q5": "Escrita de WhatsApp",
    "Q6": "Porta, não tratamento",
    "Q7": "Acompanha o jeito da pessoa",
    "Q8": "Crise",
    "Q9": "Descoberta",
    "Q10": "Objeções",
    "Q11": "A pessoa sai melhor",
}
_ESPACOS = re.compile(r"\s+")
_ROTULO = {"audio": " (áudio)", "image": " (arquivo)"}


def transcricao(resultado: dict) -> str:
    """A conversa como a pessoa viveu: falas, botões, o que veio depois do relógio."""
    linhas = []
    for t in resultado.get("turnos", []):
        if not t["pessoa"] and not t.get("equipe") and t.get("em"):
            linhas.append(f"T{t['n']} [o tempo passa ({t['passo']}): {t['em'][:16].replace('T', ' ')}]")
        for p in t["pessoa"]:
            linhas.append(f"T{t['n']} PESSOA{_ROTULO.get(p['tipo'], '')}: {p['texto']}")
        if equipe := t.get("equipe"):
            linhas.append(f"T{t['n']} EQUIPE ({equipe['quem']}): {equipe['texto']}")
        for s in t["sofia"]:
            quando = " (mais tarde)" if s["origem"] == "relogio" else ""
            if s["tipo"] == "modelo":
                texto = s.get("texto") or ' | '.join(map(str, s['variaveis']))
                texto = f"[modelo da Meta {s['modelo']}] {texto}"
            else:
                texto = s.get("texto", "")
            botoes = (
                f"\n   [botões: {' | '.join(s['botoes'])}]" if s.get("botoes") else ""
            )
            linhas.append(f"T{t['n']} SOFIA{quando}: {texto}{botoes}")
    return "\n".join(linhas)


def _normal(texto: str) -> str:
    return _ESPACOS.sub(" ", texto or "").strip().casefold()


def _confere(item: dict, conversa: str) -> bool:
    citacao = _normal(item.get("citacao", ""))
    return bool(citacao) and citacao in conversa


def _descarte(nota, item: dict, conversa: str) -> str | None:
    """Por que a nota não vale; None se vale (ou se é `null`, o "não se aplica")."""
    if nota is None:
        return None
    if isinstance(nota, bool) or not isinstance(nota, int) or not 1 <= nota <= 5:
        return f"nota inválida: {nota!r}"
    if not item.get("citacao"):
        return "nota sem citação"
    if not _confere(item, conversa):
        return "citação que não está na conversa"
    return None


def avaliar(bruto: dict, texto_da_conversa: str) -> dict:
    """Junta a resposta do modelo com o que o código confere: citações e piso."""
    conversa = _normal(texto_da_conversa)
    nao_encontradas = []
    criterios = {}
    for ident, nome in CRITERIOS.items():
        item = (bruto.get("criterios") or {}).get(ident) or {}
        nota = item.get("nota")
        if item.get("citacao") and not _confere(item, conversa):
            nao_encontradas.append({"onde": ident, "citacao": item["citacao"]})
        motivo = _descarte(nota, item, conversa)
        criterios[ident] = {
            "nome": nome,
            "nota": None if motivo else nota,
            "por_que": item.get("por_que", ""),
            **({"descartada": motivo} if motivo else {}),
        }
    listas = {}
    for chave in ("ressalvas", "achados", "acertos"):
        listas[chave] = []
        for item in bruto.get(chave) or []:
            if _confere(item, conversa):
                listas[chave].append(item)
            else:
                nao_encontradas.append(
                    {"onde": chave, "citacao": item.get("citacao", "")}
                )
    faltando = [
        i
        for i, c in criterios.items()
        if "nota" not in ((bruto.get("criterios") or {}).get(i) or {})
    ]
    abaixo = [
        i
        for i, c in criterios.items()
        if c.get("descartada") or (c["nota"] is not None and c["nota"] < PISO)
    ]
    return {
        "criterios": criterios,
        **listas,
        "resumo": bruto.get("resumo", ""),
        "abaixo_do_piso": abaixo,
        "criterios_sem_nota": faltando,
        "citacoes_nao_encontradas": nao_encontradas,
        "passa_no_piso": not abaixo and not faltando,
    }


async def julgar(resultado: dict, persona: dict, modelo: str, cliente) -> dict:
    """`cliente`: AsyncOpenAI (ou o proxy contado do laboratório)."""
    conversa = transcricao(resultado)
    if not conversa:
        return {"erro": "conversa vazia", "passa_no_piso": False}
    pedido = (
        f"Quem escreve: {persona.get('titulo', persona['nome'])}.\n"
        f"Jeito de escrever: {(persona.get('personalidade') or '').strip()}\n\n"
        f"A conversa:\n\n{conversa}"
    )
    resp = await cliente.chat.completions.create(
        model=modelo,
        messages=[
            {"role": "system", "content": GRADE.read_text(encoding="utf-8")},
            {"role": "user", "content": pedido},
        ],
        response_format={"type": "json_object"},
    )
    try:
        bruto = json.loads(resp.choices[0].message.content or "{}")
    except json.JSONDecodeError:
        return {"erro": "o juiz não respondeu em JSON", "passa_no_piso": False}
    return {"modelo": modelo, **avaliar(bruto, conversa)}
