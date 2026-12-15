"""Montagem de cada chamada ao modelo (núcleo 2.4).

Prompt de voz + voz do fluxo (quando tem) + prompt da etapa + Fatos da Allos (sem os
valores) + resumo do estado; as mensagens recentes vão como histórico. Nas objeções da
terapia entram também os argumentos disponíveis. Toda chamada leva as ferramentas gerais
do núcleo; nas etapas da venda, também `programar_retomada` e `mudar_caminho`.
"""

from app.sofia2 import estado as est
from app.sofia2.modelos import EstadoConversa


def _ferramenta(nome: str, descricao: str, propriedades: dict, obrigatorias=()) -> dict:
    return {
        "type": "function",
        "function": {
            "name": nome,
            "description": descricao,
            "parameters": {
                "type": "object",
                "properties": propriedades,
                "required": list(obrigatorias),
            },
        },
    }


_TEXTO = {"type": "string"}

FERRAMENTAS_GERAIS = (
    _ferramenta(
        "acionar_crise",
        "Risco imediato, iminente e significativo, de quem escreve ou de quem ela fala.",
        {"trecho": _TEXTO},
    ),
    _ferramenta(
        "chamar_coordenadora",
        "Passa para a coordenadora da clínica, com um motivo da etapa.",
        {
            "motivo": _TEXTO,
            "resumo": {"type": "string", "description": "uma linha, inicial minúscula"},
        },
        ("motivo", "resumo"),
    ),
    _ferramenta(
        "registrar_pedido_dados",
        "Pedido sobre os dados da pessoa: ver, corrigir ou apagar.",
        {
            "tipo": {"type": "string", "enum": ["ver", "corrigir", "apagar"]},
            "pedido": _TEXTO,
        },
        ("tipo", "pedido"),
    ),
)

FERRAMENTAS_DA_VENDA = (
    _ferramenta(
        "programar_retomada",
        "Dia combinado para chamar a pessoa: o que ela escreveu, amanhã, semana que vem ou mês que vem.",
        {"dia": _TEXTO},
        ("dia",),
    ),
    _ferramenta(
        "mudar_caminho",
        "A pessoa passou a procurar outro serviço (ou, na descoberta, é menor de idade).",
        {"caminho": {"type": "string", "enum": ["outro_servico", "menor_de_idade"]}},
        ("caminho",),
    ),
)


def montar_system(
    prompts: dict[str, str],
    fatos: str,
    estado: EstadoConversa,
    prompt_etapa: str,
    argumentos: str | None = None,
) -> str:
    """`prompt_etapa` é a chave de `carregar_prompts` (ex.: `terapia/descoberta`)."""
    partes = [
        prompts["nucleo/voz"],
        prompts.get(f"{estado.fluxo}/voz-da-{estado.fluxo}")
        or prompts.get(f"{estado.fluxo}/voz-de-{estado.fluxo}"),
        prompts[prompt_etapa],
        argumentos and f"## Argumentos disponíveis\n\n{argumentos}",
        f"## Fatos da Allos\n\n{fatos}",
        f"## Estado da conversa\n\n{est.resumo(estado)}",
    ]
    return "\n\n---\n\n".join(p for p in partes if p)


def ferramentas(da_etapa: list[dict], venda: bool) -> list[dict]:
    return [*FERRAMENTAS_GERAIS, *(FERRAMENTAS_DA_VENDA if venda else ()), *da_etapa]
