"""Valores editáveis pela Thainá no painel (preço, follow-up, presença, debounce).

Ficam na tabela `configuracao` (chave/valor texto). Um cache em memória evita ler
o banco a cada mensagem; é populado no startup (main.lifespan) e atualizado a
cada salvamento no painel. O Render free roda 1 instância, então o cache em
memória basta; o padrão de cada campo vem das settings (env/código), e o valor
salvo no painel tem prioridade sobre o env.
"""

import logging
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Configuracao

logger = logging.getLogger(__name__)


class Campo(NamedTuple):
    """Metadados de um ajuste do painel.

    É `NamedTuple` e não `dataclass` de propósito: os três primeiros itens
    continuam acessíveis por índice (`campo[0]`, `campo[2]`), que é como o
    router e os testes antigos liam isto quando `CAMPOS` era tupla pura.

    `ajuda` existe porque a tela não tinha onde pôr explicação: o rótulo virava
    a frase inteira ("Desconto máximo que a Sofia pode oferecer sozinha na
    terapia (%) — 0 desliga") e o resto do contexto ia pra um bloco solto no
    rodapé, longe do campo que ele explicava. `prefixo`/`sufixo` tiram a unidade
    do rótulo e a colam no input (R$ 200, 20 h, 10 %).
    """

    rotulo: str
    padrao: object
    tipo: str  # "int" | "bool" | "texto"
    ajuda: str = ""
    grupo: str = "outros"
    prefixo: str = ""
    sufixo: str = ""


# Seções da tela, na ordem em que aparecem. A primeira é a que muda o que a
# Sofia FAZ; as outras só ajustam números do que ela já faz.
GRUPOS: list[tuple[str, str, str, str]] = [
    (
        "automacoes",
        "O que a Sofia faz sozinha",
        "bi-magic",
        "Cada chave liga um comportamento automático. Desligar é sempre seguro — "
        "ela simplesmente para de fazer aquilo.",
    ),
    (
        "valores",
        "Valores que ela informa",
        "bi-cash-coin",
        "Os números que a Sofia fala na conversa e usa pra gerar link de pagamento.",
    ),
    (
        "ritmo",
        "Ritmo das conversas",
        "bi-clock",
        "O WhatsApp só deixa mandar mensagem livre até <b>24 h</b> depois da última "
        "mensagem do paciente. Por isso tudo aqui é menor que 24.",
    ),
    (
        "alertas",
        "Quando me avisar de uma pesquisa",
        "bi-bell",
        'Nota <b>abaixo</b> do valor aparece em "Precisa de você agora". '
        "<em>Em 0, aquele aviso fica desligado.</em>",
    ),
]

# chave -> Campo. A ordem aqui é a ordem dentro de cada grupo.
CAMPOS: dict[str, Campo] = {
    # --- Cobrança da mensalidade (Demanda D) ---
    # Desligada por padrão, de propósito. É o mesmo desenho das travas
    # SOFIA_PESQUISAS_* do Hamilton: um fluxo automático que fala de DINHEIRO com
    # paciente sobe dark e é ligado por ato explícito de quem opera, nunca por
    # deploy. Desligada, o cron não aborda ninguém e nada mais muda.
    "cobranca_ativa": Campo(
        "Cobrar a mensalidade",
        False,
        "bool",
        "Depois que o terapeuta marca a primeira sessão como <b>realizada</b>, a Sofia "
        "manda o valor, o Pix e o link do cartão — e insiste uma vez. "
        "<em>Ligada, ela fala de dinheiro com o paciente sem passar por você.</em>",
        "automacoes",
    ),
    # Contrato terapêutico assinado (Demanda E). Desligado por padrão, e com
    # chave PRÓPRIA — não pendurada na `cobranca_ativa`.
    #
    # A cobrança nunca rodou em produção. Estrear as duas ao mesmo tempo, no mesmo
    # turno que fala de dinheiro com paciente, é o tipo de risco que este projeto
    # já pagou: o parcelado do Stripe subiu sem ter rodado de verdade uma vez e
    # passou 18 assinaturas cobrando pra sempre. Liga-se a cobrança primeiro,
    # sozinha, e o contrato semanas depois.
    "contrato_ativo": Campo(
        "Mandar o contrato pra assinar",
        False,
        "bool",
        "Junto da cobrança da mensalidade, a Sofia manda o contrato terapêutico "
        "pra pessoa assinar pelo celular. <em>Assinar não trava o atendimento: quem "
        "não assinar aparece na tela Hoje.</em>",
        "automacoes",
    ),
    # Interruptor da pesquisa de ENTRADA (ORS de linha de base), e só dela.
    #
    # Nasce LIGADA, ao contrário da cobrança: ela não fala de dinheiro e não tem
    # como virar disparo em massa — só dispara em cadastro que a Sofia acabou de
    # fazer, um por vez. As outras três pesquisas continuam presas às travas
    # SOFIA_PESQUISAS_* do Hamilton, que existem pra segurar uma coisa diferente
    # (o acumulado de anos de pendentes que os signals criaram). Amarrar as duas
    # coisas fazia "ligar a linha de base" ser uma decisão de risco alto quando
    # devia ser de risco zero.
    "pesquisa_entrada_ativa": Campo(
        "Pedir o ORS de entrada",
        True,
        "bool",
        "Logo depois do cadastro de terapia, a Sofia colhe as quatro notas de linha "
        "de base. Sem isso não dá pra medir a evolução do paciente depois.",
        "automacoes",
    ),
    # Nasce LIGADA, e aqui a convenção das outras chaves se INVERTE: em pesquisa e
    # cobrança, desligado = a Sofia não faz nada. Nesta, desligado = as assinaturas
    # de parcelado seguem cobrando depois da última parcela combinada. O estado
    # seguro é ligado.
    "limitar_parcelado_ativo": Campo(
        "Encerrar o parcelado na última parcela",
        True,
        "bool",
        "A avaliação neuropsicológica parcelada é uma assinatura mensal, e o Stripe não "
        "aceita marcar o fim na criação. Ligada, a Sofia marca o encerramento assim que a "
        "pessoa paga. <em>Desligada, a cobrança não para sozinha.</em>",
        "automacoes",
    ),
    "transcrever_audio": Campo(
        "Ouvir áudios",
        settings.transcrever_audio,
        "bool",
        "Transcreve o áudio do paciente e responde em texto. <em>Tem custo por minuto.</em> "
        "Desligada, todo áudio vira escalada pra você.",
        "automacoes",
    ),
    "simular_digitacao": Campo(
        'Mostrar "digitando…" e o visto',
        settings.simular_digitacao,
        "bool",
        "Os tiques azuis e o indicador de digitação, como uma pessoa faria.",
        "automacoes",
    ),
    # Revisão da fala antes de sair (24/11/2026, ideia do Parlant). Nasce LIGADA:
    # é rede de proteção, como o `saida.limpar`, e falha aberta — revisor fora não
    # cala a Sofia. Desligar só economiza uma chamada ao modelo por resposta.
    "revisar_respostas": Campo(
        "Conferir a resposta antes de enviar",
        True,
        "bool",
        "Antes de mandar, a Sofia confere se não está dizendo que fez algo que não fez, "
        "dizendo que não consegue algo que consegue, chamando a pessoa pelo nome errado, "
        "se repetindo ou respondendo comprido demais, e corrige. "
        "<em>Custa uma chamada a mais ao modelo por resposta.</em>",
        "automacoes",
    ),
    # Modo teste (17/11/2026, refeito em 24/11): a equipe testando o fluxo de
    # paciente em produção pelo próprio celular. Era um interruptor que valia para
    # TODO terapeuta: ligado, o terapeuta de verdade que respondia a um lembrete
    # perdia a marca e virava lead — triagem, follow-up "ainda tem interesse?" e a
    # Sofia dizendo "ficou registrado" sobre pagamento que ela não registra (caso
    # da Amanda, 23/11). Agora só vale para os números listados aqui.
    "numeros_modo_teste": Campo(
        "Modo teste: celulares da equipe atendidos como paciente",
        "",
        "texto",
        "Celulares de terapeutas da equipe que vão testar o fluxo de paciente, separados "
        "por vírgula, ex.: (31) 98888-7777, (31) 97777-6666. Só esses números perdem a "
        "marca de terapeuta. <em>Em branco, o modo teste fica desligado. Ao tirar um "
        "número da lista, ele volta a ser terapeuta na próxima mensagem.</em>",
        "automacoes",
    ),
    "numeros_sofia2": Campo(
        "Sofia nova: celulares atendidos em teste",
        "",
        "texto",
        "Celulares separados por vírgula, ex.: (31) 98888-7777. Só esses números são "
        "atendidos pela Sofia nova, ainda em teste; todos os outros seguem com a Sofia de "
        "hoje. Celular de terapeuta precisa estar também no modo teste. "
        "<em>Em branco, a Sofia nova fica desligada.</em>",
        "automacoes",
    ),
    "preco_terapia_mensal": Campo(
        "Mensalidade da terapia",
        settings.preco_terapia_mensal,
        "int",
        "Cobrada na entrada e todo mês depois disso.",
        "valores",
        prefixo="R$",
    ),
    "preco_clinica_allos": Campo(
        "Mensalidade da Clínica Allos",
        settings.preco_clinica_allos,
        "int",
        "Só psicólogos formados, escolhidos pela Allos. A Sofia fala dela quando a "
        "pessoa pergunta por psicólogo formado ou por outra opção. Quem escolhe a "
        "Clínica Allos é cadastrado e cobrado com este valor, sem valor social.",
        "valores",
        prefixo="R$",
    ),
    "preco_neuro": Campo(
        "Orçamento da neuroavaliação",
        settings.preco_neuro,
        "int",
        "A Sofia informa e passa pra Amanda — ela não fecha neuro sozinha.",
        "valores",
        prefixo="R$",
    ),
    "parcelas_max": Campo(
        "Parcelas máximas no cartão",
        settings.parcelas_max,
        "int",
        "Vale pra neuro. São cobranças mensais no cartão, não parcelamento da operadora.",
        "valores",
        sufixo="×",
    ),
    "preco_terapia_minimo": Campo(
        "Menor mensalidade que ela pode fazer sozinha",
        settings.preco_terapia_minimo,
        "int",
        "Quando a pessoa diz que o valor não cabe, a Sofia pode baixar até aqui. "
        "Abaixo disso ela passa a conversa pra você analisar. "
        "<em>Em 0, ela nunca baixa o valor.</em>",
        "valores",
        prefixo="R$",
    ),
    "preco_terapia_primeira_oferta": Campo(
        "Primeira oferta de valor menor",
        settings.preco_terapia_primeira_oferta,
        "int",
        "A Sofia nunca começa pelo menor valor: oferece este primeiro e, se ainda não "
        "couber, baixa para o menor. <em>Em 0, ela oferece o menor direto.</em>",
        "valores",
        prefixo="R$",
    ),
    # Vazia = a Sofia não oferece Pix (só o link do cartão). Não é segredo — é o
    # CNPJ que já vai na nota —, então mora aqui e não nas env vars: muda sem deploy.
    "chave_pix": Campo(
        "Chave Pix da Allos",
        "50.990.346/0001-52",
        "texto",
        "É o CNPJ que já vai na nota. <em>Em branco, a Sofia oferece só o cartão.</em>",
        "valores",
    ),
    "template_pagamento_pendente": Campo(
        "Template do aviso de pagamento pendente",
        "pagamento_pendente_terapeuta",
        "texto",
        "Nome do template aprovado na Meta que avisa o terapeuta de que um paciente "
        "não pagou a 1ª mensalidade. Recebe o primeiro nome do terapeuta como {{1}} e "
        'tem um botão "Ver". <em>Em branco, o botão "Avisar terapeuta" fica desligado.</em>',
        "valores",
    ),
    "template_inicio_contato": Campo(
        "Template para iniciar contato",
        "inicio_contato_allos",
        "texto",
        "Nome do template aprovado na Meta que a equipe usa para falar com quem não "
        "escreveu nas últimas 24h. Ele recebe o nome da pessoa como {{1}}. "
        "<em>Em branco, o botão “Iniciar contato” fica desligado.</em>",
        "valores",
    ),
    "debounce_segundos": Campo(
        "Espera antes de responder",
        int(settings.debounce_segundos),
        "int",
        "Junta as mensagens que chegam em rajada numa resposta só, em vez de responder cada linha.",
        "ritmo",
        sufixo="seg",
    ),
    "followup_horas": Campo(
        "Cutucar o lead que sumiu",
        settings.followup_horas,
        "int",
        "Quem parou de responder recebe uma mensagem, uma vez só.",
        "ritmo",
        sufixo="h",
    ),
    # Lembrete único da cobrança. Tem que caber na janela de 24h da Meta, igual ao
    # follow-up: passada ela, só template resolve, e não temos template aprovado.
    "cobranca_lembrete_horas": Campo(
        "Lembrete da cobrança",
        20,
        "int",
        "Se não respondeu sobre a mensalidade, a Sofia lembra uma vez.",
        "ritmo",
        sufixo="h",
    ),
    # Limiares dos alertas de pesquisa. Nota ABAIXO do valor alerta a Thainá.
    # Padrão literal (não vem de env, diferente da maioria dos campos): o ponto
    # destes três é serem apertados ou afrouxados no painel conforme o volume
    # incomodar, e uma env var seria um botão que ninguém usaria. Zero desliga.
    "alerta_nota_terapeuta": Campo(
        "Nota do terapeuta",
        6,
        "int",
        "Como o paciente avaliou quem o atendeu.",
        "alertas",
        sufixo="/10",
    ),
    "alerta_nota_sofia": Campo(
        "Nota do acolhimento (a Sofia)",
        6,
        "int",
        "Como ele avaliou a própria conversa com o bot.",
        "alertas",
        sufixo="/10",
    ),
    "alerta_nota_indicacao": Campo(
        "Nota de indicação",
        6,
        "int",
        "O quanto ele indicaria a Allos pra outra pessoa.",
        "alertas",
        sufixo="/10",
    ),
}


def campos_do_grupo(grupo: str) -> dict[str, Campo]:
    return {c: campo for c, campo in CAMPOS.items() if campo.grupo == grupo}


# Configuração da Sofia-2 (`/painel/config-sofia2`). Fica fora de `CAMPOS` porque o
# POST de `/painel/config` grava como desligado todo interruptor que não veio no
# formulário dele. O padrão de cada valor é o que o código e os textos usavam fixo
# (menos a ligação da devolução, que ainda não tem prazo no código).
_DESTINO = (
    "Um link, um e-mail ou um telefone, que a Sofia passa à pessoa. "
    "<em>Em branco, ela chama a coordenadora (<code>nao_e_paciente</code>).</em>"
)
CAMPOS_SOFIA2: dict[str, Campo] = {
    "envio_abertura_hora": Campo(
        "Começa a mandar às",
        9,
        "int",
        "Mensagem que a Sofia inicia (modelo da Meta) só sai dentro deste horário. "
        "<em>A crise e o paciente em risco saem a qualquer hora.</em>",
        sufixo="h",
    ),
    "envio_fechamento_hora": Campo(
        "Para de mandar às",
        21,
        "int",
        "Fora do horário, espera a abertura do dia seguinte.",
        sufixo="h",
    ),
    "prazo_paciente_novo_horas": Campo(
        "Paciente novo: o terapeuta toca no aviso em",
        24,
        "int",
        "Depois disso, a coordenadora e o supervisor recebem o aviso, juntos.",
        sufixo="h",
    ),
    "prazo_confirmacao_terapeuta_horas": Campo(
        "Confirmação da primeira sessão: o terapeuta responde em",
        24,
        "int",
        "Depois disso, a pergunta vai ao supervisor.",
        sufixo="h",
    ),
    "prazo_confirmacao_supervisor_dias": Campo(
        "…o supervisor responde em",
        3,
        "int",
        "Depois disso, a pergunta vai à coordenadora.",
        sufixo="dias",
    ),
    "prazo_pagou_parou_horas": Campo(
        "Pagou e não terminou a marcação: chamar a coordenadora depois de",
        24,
        "int",
        "Contadas do lembrete (ou, com a janela de 24 h fechada, do aviso de pagamento recebido).",
        sufixo="h",
    ),
    "link_detalhes": Campo(
        "Página de detalhes dos dados",
        f"{settings.base_url}/privacidade",
        "texto",
        "Vai no aviso de IA. Troque pelo endereço no site da Allos quando a página for publicada lá.",
    ),
    "link_site": Campo("Site da Allos", "", "texto"),
    "link_instagram": Campo("Instagram da Allos", "", "texto"),
    "destino_estagio": Campo("Estágio e formação", "", "texto", _DESTINO),
    "destino_parceria": Campo("Parceria", "", "texto", _DESTINO),
    "destino_fornecedor": Campo("Fornecedor", "", "texto", _DESTINO),
    "destino_imprensa": Campo("Imprensa", "", "texto", _DESTINO),
    "mensalidade_em_aberto_dias": Campo(
        "Mensalidade em aberto: avisar a equipe depois de",
        7,
        "int",
        "Dias depois do vencimento sem pagamento. Terapeuta, supervisor e coordenadora "
        "recebem o aviso juntos. <em>Não há aviso de atraso ao paciente.</em>",
        sufixo="dias",
    ),
    "prazo_ligacao_devolucao_dias": Campo(
        "Devolução: a coordenadora liga em até",
        7,
        "int",
        "Depois do estorno, o comprovante vai com o convite para uma ligação. "
        "<em>A confirmar com a equipe; a Sofia-2 ainda não usa este prazo.</em>",
        sufixo="dias",
    ),
    "link_google": Campo(
        "Deixar avaliação no Google",
        "",
        "texto",
        "Vai no pedido de avaliação dos contatos de acompanhamento (depois da primeira sessão "
        "e aos 60 dias). <em>Em branco, o pedido de avaliação não sai.</em>",
    ),
    "link_google_notas": Campo(
        "Página do Google com as notas da Allos",
        "https://maps.app.goo.gl/vXxJWsNxTCGSLbhGA",
        "texto",
        "Vai na frase do Google, na apresentação.",
    ),
    "link_playlist": Campo(
        "Playlist dos atendimentos simulados",
        "",
        "texto",
        "Vai na frase dos vídeos (escolha da clínica e argumentos).",
    ),
    "link_tabela_honorarios": Campo(
        "Tabela de honorários do CFP",
        "https://site.cfp.org.br/servicos/tabela-de-honorarios/",
        "texto",
        "Argumento das objeções. <em>Em branco, o argumento não é usado.</em>",
    ),
    "link_crp": Campo(
        "Consulta da inscrição no CRP",
        "https://cadastro.cfp.org.br (aba Pessoa Jurídica, registro CRP-04/PJ 04388)",
        "texto",
        "Argumento das objeções. <em>Em branco, o argumento não é usado.</em>",
    ),
    "frase_google_ativa": Campo(
        "Frase do Google",
        True,
        "bool",
        "“Nunca recebemos, de um paciente, uma nota no Google que não fosse 5 estrelas.” "
        "<em>Desligue assim que aparecer uma nota menor; sem o link das notas, ela também não sai.</em>",
    ),
    "frase_videos_ativa": Campo(
        "Frase dos vídeos",
        True,
        "bool",
        "“Dá pra ver como eles atendem, em sessões com pacientes simulados.” "
        "<em>Sem o link da playlist, ela não sai.</em>",
    ),
    "frase_fila_ativa": Campo(
        "Frase da fila",
        True,
        "bool",
        "“…mas ela costuma andar bem rápido”, na faixa sem vaga. "
        "<em>Desligue se a espera das filas de R$ 200 e R$ 150 crescer.</em>",
    ),
    "ordem_argumentos": Campo(
        "Ordem do banco de argumentos",
        "",
        "texto",
        "Um id por linha, na ordem de preferência; vale dentro de cada grupo. Id que não "
        "estiver aqui vem depois, na ordem do arquivo. <em>Em branco, vale a ordem do arquivo.</em>",
    ),
}

# (chave, título, ícone, descrição, campos). Os preços ficam fora até a Sofia-2 lê-los: hoje
# estão nos textos do pacote e na tabela de valores do Hamilton.
GRUPOS_SOFIA2: list[tuple[str, str, str, str, tuple[str, ...]]] = [
    (
        "envio",
        "Núcleo · horário de envio",
        "bi-clock",
        "Vale para as mensagens que a Sofia começa, por modelo da Meta.",
        ("envio_abertura_hora", "envio_fechamento_hora"),
    ),
    (
        "pendencias",
        "Núcleo · prazos das pendências",
        "bi-hourglass-split",
        "Quanto a equipe tem para responder antes de a pendência subir de nível.",
        (
            "prazo_paciente_novo_horas",
            "prazo_confirmacao_terapeuta_horas",
            "prazo_confirmacao_supervisor_dias",
            "prazo_pagou_parou_horas",
        ),
    ),
    (
        "links_gerais",
        "Núcleo · links gerais",
        "bi-link-45deg",
        "",
        ("link_detalhes", "link_site", "link_instagram"),
    ),
    (
        "destinos",
        "Núcleo · quem não procura atendimento",
        "bi-signpost-split",
        "Para onde a Sofia leva cada pedido. A coordenadora é o destino enquanto nada for configurado.",
        (
            "destino_estagio",
            "destino_parceria",
            "destino_fornecedor",
            "destino_imprensa",
        ),
    ),
    (
        "prazos_terapia",
        "Terapia · prazos da cobrança e da devolução",
        "bi-calendar-check",
        "",
        ("mensalidade_em_aberto_dias", "prazo_ligacao_devolucao_dias"),
    ),
    (
        "links_terapia",
        "Terapia · links",
        "bi-link",
        "",
        (
            "link_google",
            "link_google_notas",
            "link_playlist",
            "link_tabela_honorarios",
            "link_crp",
        ),
    ),
    (
        "frases",
        "Terapia · frases",
        "bi-toggles",
        "Cada chave tira uma frase do texto, sem mexer no resto.",
        ("frase_google_ativa", "frase_videos_ativa", "frase_fila_ativa"),
    ),
    (
        "argumentos",
        "Terapia · banco de argumentos",
        "bi-list-ol",
        "A ordem é a de preferência, usada quando nada no que a pessoa disse aponta para um argumento.",
        ("ordem_argumentos",),
    ),
]

TODOS = {**CAMPOS, **CAMPOS_SOFIA2}
_cache: dict[str, object] = {chave: campo.padrao for chave, campo in TODOS.items()}


def _tipo(chave: str) -> str:
    return TODOS[chave].tipo


def _parse(chave: str, texto: str):
    """Converte o texto guardado no banco pro tipo do campo."""
    tipo = _tipo(chave)
    if tipo == "bool":
        return str(texto).strip().lower() in ("true", "1", "sim", "on")
    if tipo == "texto":
        # Sem int(): campo livre. Vazio é um valor válido (desliga o que depende dele).
        return str(texto).strip()
    return int(texto)


def _serialize(chave: str, valor) -> str:
    """Converte o valor pro texto que vai pro banco."""
    tipo = _tipo(chave)
    if tipo == "bool":
        return "true" if valor else "false"
    if tipo == "texto":
        return str(valor).strip()
    return str(int(valor))


def valores() -> dict[str, object]:
    """Snapshot dos valores atuais (cópia, pra ninguém mutar o cache por engano)."""
    return dict(_cache)


def valor(chave: str):
    return _cache.get(chave, TODOS[chave].padrao)


async def carregar_do_banco(db: AsyncSession) -> None:
    """Sobrepõe os padrões com o que estiver salvo no banco. Chamado no startup."""
    rows = (await db.execute(select(Configuracao))).scalars().all()
    for r in rows:
        if r.chave in TODOS:
            try:
                _cache[r.chave] = _parse(r.chave, r.valor)
            except (TypeError, ValueError):
                logger.warning("Config inválida ignorada: %s=%r", r.chave, r.valor)


async def salvar(db: AsyncSession, novos: dict) -> None:
    """Persiste (upsert) os valores informados e atualiza o cache em memória."""
    for chave, valor_novo in novos.items():
        if chave not in TODOS:
            continue
        texto = _serialize(chave, valor_novo)
        existente = (
            await db.execute(select(Configuracao).where(Configuracao.chave == chave))
        ).scalar_one_or_none()
        if existente:
            existente.valor = texto
        else:
            db.add(Configuracao(chave=chave, valor=texto))
        _cache[chave] = _parse(chave, texto)
    await db.commit()
