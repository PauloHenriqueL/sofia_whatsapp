"""Exporta conversas reais, ANONIMIZADAS, para estudar onde a Sofia perde gente.

Só lê. Roda contra o banco que estiver em `DATABASE_URL` (em Postgres a
transação é aberta como READ ONLY, então nem um bug aqui consegue escrever).

    # banco local (teste do script)
    python scripts/exportar_conversas_anonimas.py

    # produção: a URL fica só na variável da sessão do terminal, nunca em arquivo
    $env:DATABASE_URL = "postgresql://..."   # copiada do Render (Environment) ou do Neon
    python scripts/exportar_conversas_anonimas.py --desde 2026-11-15

Saída em `laboratorio/reais/` (no .gitignore): um `.md` por conversa e um
`indice.md`. O que é trocado antes de gravar:

- nome da pessoa (o de `dados_coletados` e o que ela disser depois de "me chamo",
  "sou a/o", "meu nome é") -> [NOME]
- telefone, CPF, CEP e qualquer número com 8+ dígitos -> [NÚMERO]
- e-mail -> [EMAIL]; data completa (dd/mm/aaaa) -> [DATA]; link -> [LINK]
- o número do WhatsApp nunca é gravado; a conversa vira um código (c001, c002…)

🔴 Anonimização de texto livre por regra NÃO é garantia. Nome de terceiro
("minha filha Júlia"), cidade pequena, empresa e história de vida passam. Por
isso a pasta é ignorada pelo git, e o conteúdo é para análise local: leia uma
amostra antes de mostrar a qualquer pessoa ou ferramenta.
"""

import argparse
import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from sqlalchemy import select, text  # noqa: E402

from app.database import async_session, engine  # noqa: E402
from app.models import Conversa, Escalada, Mensagem  # noqa: E402

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LINK = re.compile(r"https?://\S+")
_DATA = re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b")
_NUMERO = re.compile(r"\(?(?:\+?\d[\s().-]{0,2}){8,}")
_APRESENTACAO = re.compile(
    r"(?i)\b(me chamo|meu nome é|meu nome e|sou a|sou o|aqui é a|aqui é o|aqui e a|aqui e o)"
    r"\s+((?:[A-ZÀ-Ý][\wà-ÿ]+\s?){1,4})"
)
# Quem fala pela Allos: o nome dela não é dado de paciente e ajuda a ler.
_NOMES_DA_CASA = {"sofia", "allos"}
# Mensagens fixas do encaminhamento trazem o nome completo do terapeuta.
_TERAPEUTA_NA_PROPOSTA = re.compile(r"(?m)^(Terapeuta:)\s*.+$")
_TERAPEUTA_CONFIRMOU = re.compile(
    r"(Tudo certo! (?:A terapeuta |O terapeuta )?)(.+?)( confirmou o seu atendimento)"
)


def _nomes_de(conversa: Conversa) -> set[str]:
    dados = conversa.dados_coletados or {}
    nomes: set[str] = set()
    for chave in ("nome_completo", "nome", "nome_responsavel"):
        for parte in str(dados.get(chave) or "").split():
            if len(parte) >= 3 and parte.lower() not in _NOMES_DA_CASA:
                nomes.add(parte)
    return nomes


def anonimizar(texto: str | None, nomes: set[str]) -> str:
    if not texto:
        return ""
    t = _LINK.sub("[LINK]", texto)
    t = _TERAPEUTA_NA_PROPOSTA.sub(r"\1 [TERAPEUTA]", t)
    t = _TERAPEUTA_CONFIRMOU.sub(r"\1[TERAPEUTA]\3", t)
    t = _EMAIL.sub("[EMAIL]", t)
    t = _DATA.sub("[DATA]", t)
    t = _NUMERO.sub("[NÚMERO] ", t)

    def _troca(m: re.Match) -> str:
        return m.group(0) if m.group(2).strip().lower() in _NOMES_DA_CASA else f"{m.group(1)} [NOME]"

    t = _APRESENTACAO.sub(_troca, t)
    for nome in sorted(nomes, key=len, reverse=True):
        t = re.sub(rf"(?i)\b{re.escape(nome)}\b", "[NOME]", t)
    return t.strip()


def _quem(m: Mensagem) -> str:
    if m.origem == "paciente":
        return "PESSOA"
    if m.origem == "thaina":
        return "EQUIPE"
    return "SOFIA"


def _desfecho(c: Conversa, motivos: list[str]) -> str:
    if c.paciente_hamilton_id:
        return "cadastrou"
    if motivos:
        return "escalou sem cadastro"
    return "parou sem cadastro"


async def exportar(desde: datetime | None, limite: int, pasta: Path) -> int:
    pasta.mkdir(parents=True, exist_ok=True)
    linhas_indice = ["| código | desfecho | mensagens | última fala foi de | escaladas |", "|---|---|---|---|---|"]
    async with async_session() as db:
        if engine.dialect.name == "postgresql":
            await db.execute(text("SET TRANSACTION READ ONLY"))
        consulta = select(Conversa).where(Conversa.eh_terapeuta.is_(False)).order_by(Conversa.id)
        if desde:
            consulta = consulta.where(Conversa.criada_em >= desde)
        conversas = (await db.execute(consulta.limit(limite))).scalars().all()

        n = 0
        for c in conversas:
            msgs = (
                (await db.execute(select(Mensagem).where(Mensagem.conversa_id == c.id).order_by(Mensagem.id)))
                .scalars()
                .all()
            )
            if not any(m.origem == "paciente" for m in msgs):
                continue
            motivos = list(
                (await db.execute(select(Escalada.motivo).where(Escalada.conversa_id == c.id))).scalars().all()
            )
            n += 1
            codigo = f"c{n:03d}"
            nomes = _nomes_de(c)
            inicio = msgs[0].criada_em
            desfecho = _desfecho(c, motivos)
            corpo = [f"# {codigo}: {desfecho}", "", f"Escaladas: {', '.join(motivos) or 'nenhuma'}", ""]
            for m in msgs:
                minutos = int((m.criada_em - inicio).total_seconds() // 60) if m.criada_em and inicio else 0
                marca = f"+{minutos // 1440}d{(minutos % 1440) // 60:02d}h{minutos % 60:02d}"
                tipo = "" if m.tipo == "texto" else f" ({m.tipo})"
                corpo.append(f"**{_quem(m)}** `{marca}`{tipo}: {anonimizar(m.texto, nomes)}")
                corpo.append("")
            (pasta / f"{codigo}.md").write_text("\n".join(corpo), encoding="utf-8")
            linhas_indice.append(
                f"| {codigo} | {desfecho} | {len(msgs)} | {_quem(msgs[-1])} | {', '.join(motivos) or '-'} |"
            )
    (pasta / "indice.md").write_text("\n".join(linhas_indice) + "\n", encoding="utf-8")
    return n


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--desde", help="só conversas criadas a partir desta data (AAAA-MM-DD)")
    p.add_argument("--limite", type=int, default=300)
    p.add_argument("--saida", default=str(RAIZ / "laboratorio" / "reais"))
    a = p.parse_args()
    desde = datetime.fromisoformat(a.desde) if a.desde else None
    print(f"Banco: {engine.dialect.name} (host oculto). Só leitura.")
    total = asyncio.run(exportar(desde, a.limite, Path(a.saida)))
    print(f"{total} conversas exportadas em {a.saida}")


if __name__ == "__main__":
    main()
