"""Laboratório da Sofia-2: as personas conversam com a Sofia-2 de verdade, um juiz dá nota e o
relatório sai em markdown e HTML para a equipe e o Alan revisarem.

    python laboratorio/sofia2/rodar.py                          # todas as personas
    python laboratorio/sofia2/rodar.py --fluxo terapia --fluxo neuro
    python laboratorio/sofia2/rodar.py --persona acha-caro --repetir 3
    python laboratorio/sofia2/rodar.py --modelo-forte gpt-5.6   # mais forte na descoberta e nas objeções
    python laboratorio/sofia2/rodar.py --sem-juiz               # só as conferências automáticas
    python laboratorio/sofia2/rodar.py --fluxo relogio --sem-juiz  # cenários com horas e dias

Usa a chave da OpenAI do `.env` (Sofia, pessoa simulada e juiz). Não fala com a Meta, com o
Hamilton nem com o Asaas, e não lê conversa real. Cada conversa é um subprocesso com o seu
SQLite (ver `conversa.py`); este arquivo não importa `app`.

Saída: `laboratorio/sofia2/relatorios/<carimbo>/relatorio.md`, `relatorio.html` e
`dados.json`; o bruto de cada conversa fica em `execucoes/<carimbo>/`.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import yaml

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
FLUXOS = ("nucleo", "terapia", "neuro", "parceiros", "equipe", "relogio")

for fluxo in (sys.stdout, sys.stderr):
    if hasattr(fluxo, "reconfigure"):
        fluxo.reconfigure(encoding="utf-8", errors="replace")

import relatorio  # noqa: E402


def carregar_personas(
    fluxos: list[str] | None = None, nomes: list[str] | None = None
) -> list[dict]:
    personas = []
    for fluxo in fluxos or FLUXOS:
        arquivo = AQUI / "personas" / f"{fluxo}.yaml"
        for p in yaml.safe_load(arquivo.read_text(encoding="utf-8")):
            personas.append({**p, "_arquivo": str(arquivo)})
    if nomes:
        faltando = set(nomes) - {p["nome"] for p in personas}
        if faltando:
            raise SystemExit(f"Persona não encontrada: {', '.join(sorted(faltando))}")
        personas = [p for p in personas if p["nome"] in nomes]
    return personas


async def _uma(
    persona: dict, rep: int, pasta: Path, args, sem: asyncio.Semaphore
) -> dict:
    rotulo = f"{persona['nome']}-r{rep}"
    saida = pasta / f"{rotulo}.json"
    comando = [
        sys.executable,
        str(AQUI / "conversa.py"),
        "--persona-arquivo",
        persona["_arquivo"],
        "--persona",
        persona["nome"],
        "--saida",
        str(saida),
        "--db",
        str(pasta / f"{rotulo}.db"),
        "--turnos-max",
        str(args.turnos_max),
        "--modelo-paciente",
        args.modelo_paciente,
    ]
    if args.modelo_forte:
        comando += ["--modelo-forte", args.modelo_forte]
    if not args.sem_juiz:
        comando += ["--modelo-juiz", args.modelo_juiz]
    async with sem:
        print(f"  > {rotulo}", flush=True)
        proc = await asyncio.create_subprocess_exec(
            *comando,
            cwd=str(RAIZ),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, erro = await proc.communicate()
    if not saida.exists():
        saida.write_text(
            json.dumps(
                {
                    "persona": persona["nome"],
                    "titulo": persona.get("titulo", ""),
                    "turnos": [],
                    "motivo_parada": "erro",
                    "erro": "o subprocesso morreu antes de começar",
                    "traceback": (erro or b"").decode("utf-8", "replace")[-2000:],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    r = json.loads(saida.read_text(encoding="utf-8"))
    r["repeticao"] = rep
    piso = (r.get("juiz") or {}).get("passa_no_piso")
    print(
        f"  {'x' if r.get('erro') else 'ok'} {rotulo}: {r.get('motivo_parada')}, piso {piso}",
        flush=True,
    )
    return r


async def principal(args) -> None:
    personas = carregar_personas(args.fluxo, args.persona)
    carimbo = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    pasta = AQUI / "execucoes" / carimbo
    destino = AQUI / "relatorios" / carimbo
    pasta.mkdir(parents=True)
    destino.mkdir(parents=True)
    print(f"Rodada {carimbo}: {len(personas)} persona(s) x {args.repetir}\n")

    sem = asyncio.Semaphore(args.concorrencia)
    resultados = await asyncio.gather(
        *(
            _uma(p, rep, pasta, args, sem)
            for p in personas
            for rep in range(1, args.repetir + 1)
        )
    )
    primeiro = next((r for r in resultados if r.get("modelo_sofia")), {})
    juiz = next((r["juiz"].get("modelo") for r in resultados if r.get("juiz")), None)
    dados = relatorio.escrever(
        resultados,
        {p["nome"]: p for p in personas},
        {
            "carimbo": carimbo,
            "modelo_sofia": primeiro.get("modelo_sofia"),
            "modelo_forte": args.modelo_forte,
            "modelo_paciente": args.modelo_paciente,
            "modelo_juiz": juiz,
        },
        destino,
    )
    print(
        f"\n{dados['passam']} de {dados['julgadas']} passam no piso; "
        f"{dados['com_falha']} de {dados['total']} com conferência que falhou; "
        f"vazamentos: {dados['vazamentos']}."
    )
    print(
        f"Relatório: {destino / 'relatorio.html'}\n           {destino / 'relatorio.md'}"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--fluxo",
        action="append",
        choices=FLUXOS,
        help="só as personas deste fluxo (repete)",
    )
    p.add_argument("--persona", action="append", help="só esta persona (repete)")
    p.add_argument("--repetir", type=int, default=1)
    p.add_argument("--turnos-max", type=int, default=20)
    p.add_argument("--concorrencia", type=int, default=4)
    p.add_argument(
        "--modelo-paciente", default=os.getenv("LAB_MODELO_PACIENTE", "gpt-5.4-mini")
    )
    p.add_argument(
        "--modelo-forte",
        default=os.getenv("LAB_MODELO_FORTE"),
        help="modelo para as etapas de descoberta e objeções; sem ele, o do ar em todas",
    )
    p.add_argument(
        "--modelo-juiz",
        default=os.getenv("LAB_MODELO_JUIZ", "o-da-sofia"),
        help="'o-da-sofia' usa o modelo do ar (OPENAI_MODEL)",
    )
    p.add_argument("--sem-juiz", action="store_true")
    try:
        asyncio.run(principal(p.parse_args()))
    except KeyboardInterrupt:
        print("\ninterrompido")
