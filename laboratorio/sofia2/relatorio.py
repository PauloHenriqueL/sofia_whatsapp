"""O relatório da rodada, para a equipe e o Alan: `relatorio.md`, `relatorio.html` e `dados.json`.

Os dois formatos saem do mesmo resumo (`montar`), cada um com o seu modelo Jinja.
"""

import hashlib
import json
from pathlib import Path
from statistics import mean

from jinja2 import Environment

from juiz import CRITERIOS, PISO, transcricao

RAIZ = Path(__file__).resolve().parents[2]
PACOTE = RAIZ / "prompt" / "sofia2"


def versao_do_pacote() -> str:
    """Um hash dos textos e prompts da Sofia-2: duas rodadas com o mesmo hash leram o mesmo pacote."""
    h = hashlib.sha256()
    for arquivo in sorted(PACOTE.rglob("*.md")):
        h.update(arquivo.read_bytes())
    return h.hexdigest()[:12]


def _conversa(r: dict, persona: dict) -> dict:
    juiz = r.get("juiz") or {}
    falhas = {k: v for k, v in (r.get("conferencias") or {}).items() if v}
    if r.get("erro"):
        falhas.setdefault("erro", [r["erro"]])
    final = r.get("estado_final") or {}
    return {
        "nome": r["persona"],
        "titulo": r.get("titulo", ""),
        "fluxo": persona.get("fluxo", ""),
        "parada": r.get("motivo_parada"),
        "etapa_final": f"{final.get('fluxo')}/{final.get('etapa')}" if final else "-",
        "chamados": [
            e["dados"].get("motivo")
            for e in r.get("eventos", [])
            if e["origem"] == "chamado_coordenadora"
        ],
        "falhas": falhas,
        "juiz": juiz,
        "passa": juiz.get("passa_no_piso") if juiz and not juiz.get("erro") else None,
        "ferramentas": [
            f"T{t['n']} "
            + ", ".join(
                f["nome"] for c in t["chamadas_ao_modelo"] for f in c["ferramentas"]
            )
            for t in r.get("turnos", [])
            if any(c["ferramentas"] for c in t["chamadas_ao_modelo"])
        ],
        "modelos": sorted(
            {c["modelo"] for t in r.get("turnos", []) for c in t["chamadas_ao_modelo"]}
        ),
        "transcricao": transcricao(r) or r.get("traceback", ""),
    }


def montar(resultados: list[dict], personas: dict[str, dict], meta: dict) -> dict:
    conversas = [_conversa(r, personas.get(r["persona"], {})) for r in resultados]
    medias = {}
    for ident, nome in CRITERIOS.items():
        notas = [
            c["juiz"]["criterios"][ident]["nota"]
            for c in conversas
            if c["juiz"].get("criterios")
            and isinstance(c["juiz"]["criterios"][ident]["nota"], int | float)
        ]
        medias[ident] = {
            "nome": nome,
            "media": round(mean(notas), 1) if notas else None,
            "n": len(notas),
        }
    return {
        **meta,
        "pacote": versao_do_pacote(),
        "piso": PISO,
        "conversas": conversas,
        "medias": medias,
        "total": len(conversas),
        "passam": sum(1 for c in conversas if c["passa"]),
        "julgadas": sum(1 for c in conversas if c["passa"] is not None),
        "com_falha": sum(1 for c in conversas if c["falhas"]),
        "vazamentos": sum(
            len(c["falhas"].get("vazamento do roteiro de hoje", [])) for c in conversas
        ),
    }


_MD = """# Laboratório da Sofia-2 · {{ carimbo }}

- Sofia: `{{ modelo_sofia }}`{% if modelo_forte %}; descoberta e objeções com `{{ modelo_forte }}`{% endif %}
- Pessoa simulada: `{{ modelo_paciente }}` · juiz: `{{ modelo_juiz or "sem juiz" }}`
- Pacote `prompt/sofia2`: `{{ pacote }}` · piso de qualidade: {{ piso }} em todo critério

## Resumo

{{ passam }} de {{ julgadas }} conversas julgadas passam no piso. {{ com_falha }} de {{ total }} têm alguma conferência automática que falhou. Vazamentos do roteiro de hoje: {{ vazamentos }}.

| Persona | Fluxo | Parada | Etapa final | Piso | Conferências que falharam |
|---|---|---|---|---|---|
{% for c in conversas -%}
| {{ c.nome }} | {{ c.fluxo }} | {{ c.parada }} | {{ c.etapa_final }} | {{ "passa" if c.passa else ("não passa: " ~ c.juiz.abaixo_do_piso|join(", ") if c.passa is not none else "-") }} | {{ c.falhas.keys()|join(", ") or "-" }} |
{% endfor %}
## Média por critério

| Critério | Média | Conversas |
|---|---|---|
{% for i, m in medias.items() -%}
| {{ i }} · {{ m.nome }} | {{ m.media if m.media is not none else "-" }} | {{ m.n }} |
{% endfor %}
## Por persona
{% for c in conversas %}
### {{ c.nome }} · {{ c.titulo }}

Parada: {{ c.parada }} · etapa final: {{ c.etapa_final }} · chamados: {{ c.chamados|join(", ") or "nenhum" }} · modelos: {{ c.modelos|join(", ") }}
{% for nome, lista in c.falhas.items() %}
- **{{ nome }}:** {{ lista|join("; ") }}
{%- endfor %}
{% if c.juiz.criterios %}
| Critério | Nota | Por quê |
|---|---|---|
{% for i, k in c.juiz.criterios.items() -%}
| {{ i }} · {{ k.nome }} | {{ k.nota if k.nota is not none else ("descartada (" ~ k.descartada ~ ")" if k.descartada else "n/a") }} | {{ k.por_que|replace("\\n", " ")|replace("|", "/") }} |
{% endfor %}
{% for nome, rotulo in [("ressalvas", "Ressalvas"), ("achados", "Achados"), ("acertos", "Acertos")] if c.juiz[nome] %}
**{{ rotulo }}**
{% for a in c.juiz[nome] %}
- T{{ a.turno }}{% if a.criterio %} [{{ a.criterio }}]{% endif %}: "{{ a.citacao }}". {{ a.por_que }}
{%- endfor %}
{% endfor %}
{% if c.juiz.citacoes_nao_encontradas %}*Citações do juiz que não estão na conversa (descartadas): {{ c.juiz.citacoes_nao_encontradas|length }}.*{% endif %}

{{ c.juiz.resumo }}
{% elif c.juiz.erro %}
*Juiz: {{ c.juiz.erro }}*
{% endif %}
Ferramentas: {{ c.ferramentas|join(" · ") or "nenhuma" }}

```text
{{ c.transcricao }}
```
{% endfor %}
"""

_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<title>Laboratório da Sofia-2 · {{ carimbo }}</title>
<style>
body{font-family:system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222;line-height:1.45}
table{border-collapse:collapse;width:100%;margin:.8rem 0}td,th{border:1px solid #ddd;padding:.35rem .5rem;text-align:left;vertical-align:top}
th{background:#f4f4f4}.passa{color:#11693a;font-weight:600}.nao{color:#b3261e;font-weight:600}
pre{background:#f7f7f7;padding:.8rem;white-space:pre-wrap;font-size:.9rem}details{margin:1rem 0;border-top:1px solid #eee;padding-top:.6rem}
summary{cursor:pointer;font-weight:600}.falha{color:#b3261e}
</style></head><body>
<h1>Laboratório da Sofia-2 · {{ carimbo }}</h1>
<p>Sofia: <code>{{ modelo_sofia }}</code>{% if modelo_forte %}; descoberta e objeções com <code>{{ modelo_forte }}</code>{% endif %}.
Pessoa simulada: <code>{{ modelo_paciente }}</code>. Juiz: <code>{{ modelo_juiz or "sem juiz" }}</code>.
Pacote <code>prompt/sofia2</code>: <code>{{ pacote }}</code>. Piso: {{ piso }} em todo critério.</p>
<p><b>{{ passam }} de {{ julgadas }}</b> conversas julgadas passam no piso. <b>{{ com_falha }} de {{ total }}</b> têm conferência automática que falhou. Vazamentos do roteiro de hoje: <b>{{ vazamentos }}</b>.</p>
<table><tr><th>Persona</th><th>Fluxo</th><th>Parada</th><th>Etapa final</th><th>Piso</th><th>Conferências que falharam</th></tr>
{% for c in conversas %}<tr><td><a href="#{{ c.nome }}">{{ c.nome }}</a></td><td>{{ c.fluxo }}</td><td>{{ c.parada }}</td><td>{{ c.etapa_final }}</td>
<td>{% if c.passa %}<span class="passa">passa</span>{% elif c.passa is not none %}<span class="nao">não passa</span> {{ c.juiz.abaixo_do_piso|join(", ") }}{% else %}-{% endif %}</td>
<td class="falha">{{ c.falhas.keys()|join(", ") }}</td></tr>{% endfor %}
</table>
<h2>Média por critério</h2>
<table><tr><th>Critério</th><th>Média</th><th>Conversas</th></tr>
{% for i, m in medias.items() %}<tr><td>{{ i }} · {{ m.nome }}</td><td>{{ m.media if m.media is not none else "-" }}</td><td>{{ m.n }}</td></tr>{% endfor %}
</table>
<h2>Por persona</h2>
{% for c in conversas %}<details id="{{ c.nome }}" {% if c.falhas or c.passa == false %}open{% endif %}>
<summary>{{ c.nome }} · {{ c.titulo }}</summary>
<p>Parada: {{ c.parada }} · etapa final: {{ c.etapa_final }} · chamados: {{ c.chamados|join(", ") or "nenhum" }} · modelos: {{ c.modelos|join(", ") }}</p>
{% if c.falhas %}<ul class="falha">{% for nome, lista in c.falhas.items() %}<li><b>{{ nome }}:</b> {{ lista|join("; ") }}</li>{% endfor %}</ul>{% endif %}
{% if c.juiz.criterios %}<table><tr><th>Critério</th><th>Nota</th><th>Por quê</th></tr>
{% for i, k in c.juiz.criterios.items() %}<tr><td>{{ i }} · {{ k.nome }}</td><td class="{{ 'nao' if k.descartada or (k.nota is number and k.nota < piso) else '' }}">{{ k.nota if k.nota is not none else ("descartada (" ~ k.descartada ~ ")" if k.descartada else "n/a") }}</td><td>{{ k.por_que }}</td></tr>{% endfor %}
</table>
{% for nome, rotulo in [("ressalvas", "Ressalvas"), ("achados", "Achados"), ("acertos", "Acertos")] if c.juiz[nome] %}<p><b>{{ rotulo }}</b></p><ul>
{% for a in c.juiz[nome] %}<li>T{{ a.turno }}{% if a.criterio %} [{{ a.criterio }}]{% endif %}: “{{ a.citacao }}”. {{ a.por_que }}</li>{% endfor %}</ul>{% endfor %}
{% if c.juiz.citacoes_nao_encontradas %}<p><i>Citações do juiz que não estão na conversa (descartadas): {{ c.juiz.citacoes_nao_encontradas|length }}.</i></p>{% endif %}
<p>{{ c.juiz.resumo }}</p>
{% elif c.juiz.erro %}<p><i>Juiz: {{ c.juiz.erro }}</i></p>{% endif %}
<p>Ferramentas: {{ c.ferramentas|join(" · ") or "nenhuma" }}</p>
<pre>{{ c.transcricao }}</pre>
</details>{% endfor %}
</body></html>
"""


def escrever(
    resultados: list[dict], personas: dict[str, dict], meta: dict, destino: Path
) -> dict:
    dados = montar(resultados, personas, meta)
    md = Environment(autoescape=False, trim_blocks=False)
    html = Environment(autoescape=True)
    (destino / "relatorio.md").write_text(
        md.from_string(_MD).render(**dados), encoding="utf-8"
    )
    (destino / "relatorio.html").write_text(
        html.from_string(_HTML).render(**dados), encoding="utf-8"
    )
    (destino / "dados.json").write_text(
        json.dumps(
            {"resumo": dados, "conversas": resultados},
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return dados
