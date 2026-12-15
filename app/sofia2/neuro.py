"""Fluxo da avaliação neuropsicológica: fluxos/neuro/ (especificação e ficha) e contratos.md,
"Neuro e parceiros".

Uma etapa só, conduzida pelo prompt: explicar, convidar uma vez para o encontro de
apresentação com a diretora de neuropsicologia e passar para a coordenadora
(`neuro_reuniao`). A Sofia não fala valor nem cobra: valor e modo de pagamento são da
diretora, no encontro. Campo em `estado.campos_fluxo`:
    convite: "feito", "aceitou", "adiou" ou "recusou"
"""

from app.sofia2 import estado as est
from app.sofia2.efeito import Contexto, Efeito, Ferramenta, schema

FLUXO = ETAPA_INICIAL = "neuro"
SITUACOES = ("feito", "aceitou", "adiou", "recusou")


async def entrar(ctx: Contexto) -> Efeito:
    """Sem aviso de IA nem escolha (são da terapia): o modelo abre pelo prompt da neuro."""
    return Efeito(
        nova_etapa=(FLUXO, ETAPA_INICIAL),
        nota_ao_modelo="A pessoa procura avaliação neuropsicológica: siga o prompt da neuro "
        "a partir do primeiro passo. Não diga valor nenhum: se perguntarem o preço, diga que a "
        "diretora de neuropsicologia explica valor e modo de pagamento no encontro de apresentação.",
    )


async def registrar_convite(ctx: Contexto, argumentos: dict) -> Efeito:
    situacao = argumentos["situacao"]
    if situacao not in SITUACOES:
        return Efeito(
            nota_ao_modelo=f"Nada registrado: a situação é uma de {', '.join(SITUACOES)}."
        )
    est.registrar_campos(ctx.estado, convite=situacao)
    await est.registrar_evento(
        ctx.session,
        ctx.estado.conversa_id,
        "ferramenta",
        FLUXO,
        ctx.estado.etapa,
        {"convite": situacao},
    )
    if situacao != "aceitou":
        return Efeito()
    texto = argumentos.get("texto")
    return Efeito(
        falas=[(texto, None)] if texto else [],
        chamar_coordenadora=("neuro_reuniao", "aceitou o encontro de apresentação"),
    )


FERRAMENTAS = {
    "registrar_convite": Ferramenta(
        schema(
            "registrar_convite",
            "Registra o convite para o encontro de apresentação: feito (você convidou), "
            "aceitou, adiou ou recusou. Em aceitou, passa para a coordenadora: mande em "
            "`texto` a sua mensagem dizendo que vai passar para a equipe e que a "
            "coordenadora retorna com os horários, e não chame chamar_coordenadora junto.",
            {
                "situacao": {"type": "string", "enum": list(SITUACOES)},
                "texto": {"type": "string", "description": "só em aceitou"},
            },
            ("situacao",),
        ),
        registrar_convite,
    ),
}

ETAPAS: dict[str, tuple[str, dict[str, Ferramenta]]] = {
    ETAPA_INICIAL: ("neuro/neuro", FERRAMENTAS),
}
