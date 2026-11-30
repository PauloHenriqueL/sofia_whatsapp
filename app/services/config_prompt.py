"""Os textos da Sofia: roteiros, base de conhecimento e o contrato.

Os arquivos em `prompt/` são a **única fonte**. Até 11/2026 a tela
`/painel/prompts` deixava salvar uma versão no banco que passava na frente do
arquivo; ninguém usava, e ela fazia mudança de roteiro subir e não valer. Mudar
um texto agora é editar o arquivo e fazer deploy.

O que de fato vai pro modelo (ver `llm_client.carregar_system_prompt`): o prompt
principal (`prompt_sistema`) + a base de conhecimento (`prompt_base`).

⚠️ **`prompt_contrato` não é um prompt.** É o texto do contrato terapêutico que o
paciente **assina** (Demanda E). Ele não vai pro bot e não é referência: o Hamilton
recebe esse texto, troca os `{{MARCADORES}}` pelos dados do paciente e gera o
documento que vai pra assinatura. Ele mora aqui, e não num `.docx` guardado no
Hamilton, porque assim existe **uma fonte só** — duas cópias do mesmo contrato
divergiriam no primeiro ajuste. Por isso o `destino` de cada entrada é declarado:
editar este arquivo muda um documento jurídico.
"""

import logging
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Configuracao

logger = logging.getLogger(__name__)

_DIR = Path(__file__).resolve().parent.parent.parent / "prompt"


class Prompt(NamedTuple):
    """Metadados de um texto da Sofia.

    `NamedTuple` pelo mesmo motivo do `config_negocio.Campo`: os três primeiros
    itens continuam acessíveis por índice, que é como `padrao()` lê o arquivo.

    `destino` diz o que o texto vira, e a tela muda de acordo:
      - "bot"        -> entra no system prompt do modelo;
      - "referencia" -> ninguém consome automaticamente (ex.: a extração);
      - "documento"  -> vira um DOCUMENTO ASSINADO por paciente. Editar erra
                        pra frente, não pra trás (o PDF do que já foi assinado
                        fica guardado no Hamilton), mas ainda é jurídico.
    """

    rotulo: str
    arquivo: Path
    vai_pro_bot: bool
    destino: str = "referencia"


PROMPTS: dict[str, Prompt] = {
    "prompt_sistema": Prompt(
        "Prompt principal (roteiro da conversa)", _DIR / "roteiro.txt", True, "bot"
    ),
    "prompt_base": Prompt(
        "Base de conhecimento (respostas a dúvidas)",
        _DIR / "sofia-base-conhecimento.md",
        True,
        "bot",
    ),
    "prompt_contrato": Prompt(
        "Contrato terapêutico (o documento que o paciente assina)",
        _DIR / "contrato-terapeutico-allos.md",
        False,
        "documento",
    ),
    # Pesquisa de satisfação: substitui o prompt principal enquanto a conversa
    # está em modo pesquisa (a pessoa já é paciente, não é um lead a qualificar).
    "prompt_pesquisa": Prompt(
        "Pesquisa: como conduzir (tom e regras)",
        _DIR / "pesquisa-conducao.txt",
        True,
        "bot",
    ),
    # Os quatro roteiros. Qual deles vale é escolhido pelo `momento` da
    # `Avaliacao` no Hamilton (ver services/pesquisa.py).
    "prompt_pesquisa_entrada": Prompt(
        "Pesquisa: perguntas de entrada (antes da primeira sessão)",
        _DIR / "pesquisa-entrada.md",
        True,
        "bot",
    ),
    "prompt_pesquisa_primeira_sessao": Prompt(
        "Pesquisa: perguntas depois da primeira sessão",
        _DIR / "pesquisa-primeira-sessao.md",
        True,
        "bot",
    ),
    "prompt_pesquisa_reencaminhamento": Prompt(
        "Pesquisa: perguntas de troca de terapeuta (reencaminhamento)",
        _DIR / "pesquisa-reencaminhamento.md",
        True,
        "bot",
    ),
    "prompt_pesquisa_encerramento": Prompt(
        "Pesquisa: perguntas de encerramento (alta, desistência, sumiço)",
        _DIR / "pesquisa-encerramento.md",
        True,
        "bot",
    ),
    "prompt_pesquisa_extracao": Prompt(
        "Pesquisa: extração das respostas (não vai pro paciente)",
        _DIR / "pesquisa-extracao.txt",
        False,
        "referencia",
    ),
    # Cobrança da mensalidade (Demanda D): substitui o prompt principal enquanto a
    # conversa está em modo cobrança. Os valores concretos (mensalidade, chave Pix,
    # link do cartão) são injetados em runtime por `cobranca.montar_prompt` — este
    # arquivo é só a condução.
    "prompt_cobranca": Prompt(
        "Cobrança: como falar da mensalidade depois da primeira sessão",
        _DIR / "cobranca.md",
        True,
        "bot",
    ),
    # Conversa com TERAPEUTA da equipe (30/11/2026): hoje só o pedido de férias.
    # Substitui o prompt principal quando a conversa é de terapeuta; os dados do
    # dia, o nome e os pedidos dele entram em runtime (ver services/ferias.py).
    "prompt_terapeuta": Prompt(
        "Terapeuta: pedido de férias",
        _DIR / "terapeuta.md",
        True,
        "bot",
    ),
}

@lru_cache(maxsize=16)
def _ler_arquivo(caminho: Path) -> str:
    try:
        return caminho.read_text(encoding="utf-8").strip()
    except OSError:
        logger.exception("Não consegui ler o prompt padrão %s", caminho)
        return ""


def padrao(chave: str) -> str:
    """Texto padrão (o arquivo em `prompt/`). Vazio se o arquivo faltar."""
    return _ler_arquivo(PROMPTS[chave][1])


def texto(chave: str) -> str:
    """Texto atual: sempre o arquivo em `prompt/`.

    Existe ao lado de `padrao()` porque é o nome que o resto da app chama. Até
    11/2026 havia aqui um override salvo pelo painel; ver `avisar_textos_orfaos`.
    """
    return padrao(chave)


async def avisar_textos_orfaos(db: AsyncSession) -> list[str]:
    """Avisa, no startup, se sobrou texto salvo pela antiga tela `/painel/prompts`.

    A edição pelo painel foi removida: o arquivo em `prompt/` é a única fonte. Um
    texto salvo no banco deixou de valer **em silêncio** — e um deles pode ser o
    contrato que o paciente assina. O aviso no log é o que impede essa troca de
    passar despercebida. Não loga o conteúdo, só as chaves.
    """
    rows = (
        (await db.execute(select(Configuracao.chave).where(Configuracao.chave.in_(PROMPTS))))
        .scalars()
        .all()
    )
    chaves = sorted(rows)
    if chaves:
        logger.warning(
            "Há texto salvo pelo painel que NÃO vale mais (o arquivo em prompt/ manda): %s",
            ", ".join(chaves),
        )
    return chaves
