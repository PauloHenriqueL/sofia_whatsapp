"""Chamada da coordenadora: o motivo, a frase, quem fica com a conversa e o que enviar.

Nada é enviado aqui: as funções devolvem o `Saida` e o envio, ligado depois, usa
`escalation.alertar_equipe(db, saida.quem, saida.motivo)` (o mesmo `alerta_thaina` de hoje).
Só `flush`, nunca `commit` (ver `estado.py`).
"""

import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversa
from app.sofia2 import relogio
from app.sofia2.estado import registrar_evento
from app.sofia2.modelos import EstadoConversa
from app.sofia2.textos import textos

# Motivo -> (frase depois do nome, passa a conversa?). `{}` é o `trecho` da chamada: o
# trecho da pessoa (crise), o resumo do modelo ou o valor que o fluxo informa.
# Fonte: contratos.md, seção 3.
MOTIVOS: dict[str, tuple[str, bool]] = {
    "crise": (
        'escreveu algo que indica risco imediato e já recebeu o CVV, o SAMU e o 190: "{}"',
        True,
    ),
    "pedido_humano": ("pediu para falar com uma pessoa", True),
    "nao_e_paciente": ("não procura atendimento: {}", True),
    "outro": ("precisa de você: {}", True),
    "pagamento_nao_aparece": (
        "disse que pagou, e o pagamento não aparece no Asaas",
        False,
    ),
    "audio_sem_transcricao": ("mandou um áudio que não deu para abrir", True),
    "anexo_recebido": ("mandou um arquivo", True),
    "falha_ia": ("ficou sem resposta, porque a Sofia teve um problema", True),
    "menor_11": ("procura terapia para uma criança de {} anos", True),
    "devolucao": (
        "pediu a devolução da primeira mensalidade. O protocolo: estorno no Asaas, "
        "assinatura cancelada e o comprovante para a pessoa, com o convite para a ligação",
        True,
    ),
    "risco": ("avisou que um paciente está em risco: {}", False),
    "problema": ("contou um problema no atendimento: {}", False),
    "parceiro_parou_na_marcacao": (
        "tem o atendimento pago pelo parceiro e parou antes de terminar a marcação",
        False,
    ),
    "pagou_e_nao_terminou": ("pagou e parou antes de terminar a marcação", False),
    "terapeuta_nao_pode": (
        "precisa de outro terapeuta, porque o escolhido não pode atender",
        False,
    ),
    "troca_de_terapeuta": (
        "vai trocar de terapeuta, e quem atendia precisa saber",
        False,
    ),
    "horario_tres_buscas": ("não achou horário em três buscas", True),
    "primeira_sessao_nao_resolvida": (
        "tinha a primeira sessão marcada para {}, e ela não aconteceu nem tem data nova",
        False,
    ),
    "neuro_reuniao": (
        "aceitou o encontro de apresentação com a diretora de neuropsicologia",
        True,
    ),
}

# Texto que a pessoa recebe junto com o chamado.
_PARA_A_PESSOA = {
    "crise": "crise.pessoa",
    "devolucao": "paciente.devolucao",
    "anexo_recebido": "anexo.recebido",
}

# Limite de uma variável de modelo da Meta é 1024; a frase e o nome também entram nela.
TAMANHO_MAXIMO_TRECHO = 400


@dataclass(frozen=True)
class Saida:
    pessoa: tuple[str, ...]
    quem: str
    motivo: str
    enviar_em: datetime
    passou_a_conversa: bool


def uma_linha(texto: str, maximo: int = TAMANHO_MAXIMO_TRECHO) -> str:
    """A Meta recusa variável com quebra de linha, tabulação ou espaços seguidos."""
    return re.sub(r"\s+", " ", texto).strip()[:maximo].rstrip()


def pode_falar(estado: EstadoConversa) -> bool:
    """False enquanto a conversa está com a coordenadora: nenhum texto de etapa sai."""
    return estado.na_coordenadora_desde is None


def aviso_ao_escrever(estado: EstadoConversa) -> tuple[str, ...]:
    """`conversa.na_coordenadora`: a pessoa escreveu com a conversa na coordenadora; uma vez só.
    O painel marca `aviso_na_coordenadora` quando a coordenadora escreve primeiro."""
    if pode_falar(estado) or estado.aviso_na_coordenadora:
        return ()
    estado.aviso_na_coordenadora = True
    return textos()["conversa.na_coordenadora"].renderizar()


async def chamar_coordenadora(
    db: AsyncSession, estado: EstadoConversa, motivo: str, trecho: str | None = None
) -> Saida:
    if motivo not in MOTIVOS:
        raise ValueError(f"motivo de chamada desconhecido: {motivo!r}")
    frase, passa = MOTIVOS[motivo]
    if "{}" in frase:
        if not (trecho and trecho.strip()):
            raise ValueError(f"o motivo {motivo!r} pede o trecho")
        frase = frase.format(uma_linha(trecho))
    # Crise passa a conversa em qualquer modo; nos demais, o modo equipe só avisa.
    passa = passa and (estado.modo != "equipe" or motivo == "crise")
    if passa and pode_falar(estado):
        estado.na_coordenadora_desde = relogio.agora()
        estado.aviso_na_coordenadora = False
    conversa = await db.get(Conversa, estado.conversa_id)
    await registrar_evento(
        db,
        estado.conversa_id,
        "chamado_coordenadora",
        estado.fluxo,
        estado.etapa,
        {"motivo": motivo, "passou_a_conversa": passa},
    )
    texto_da_pessoa = _PARA_A_PESSOA.get(motivo)
    return Saida(
        pessoa=textos()[texto_da_pessoa].renderizar() if texto_da_pessoa else (),
        quem=uma_linha(estado.nome or conversa.numero_whatsapp),
        motivo=frase,
        enviar_em=relogio.proximo_envio(motivo),
        passou_a_conversa=passa,
    )


async def devolver_a_sofia(db: AsyncSession, estado: EstadoConversa) -> tuple[str, ...]:
    """A coordenadora devolve a conversa (no painel, ou fechando o chamado no Hamilton).
    Sem a conversa com ela, não há o que devolver e nada sai."""
    if pode_falar(estado):
        return ()
    estado.na_coordenadora_desde = None
    estado.aviso_na_coordenadora = False
    await registrar_evento(
        db, estado.conversa_id, "devolucao_coordenadora", estado.fluxo, estado.etapa
    )
    return textos()["conversa.sofia_de_volta"].renderizar()
