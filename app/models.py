"""Modelos SQLAlchemy: Conversa, Mensagem, Escalada.

Esquema conforme docs/referencia/sofia_briefing.md. JSON portável (JSONB em Postgres,
JSON em SQLite) e timestamps com timezone.
"""

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

# JSONB em Postgres, JSON genérico nos demais (SQLite no dev local).
JSONType = JSON().with_variant(JSONB(), "postgresql")


class Conversa(Base):
    __tablename__ = "conversa"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    numero_whatsapp: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    paciente_hamilton_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    modo: Mapped[str] = mapped_column(String(10), default="bot", index=True)
    estado: Mapped[str] = mapped_column(String(30), default="novo")
    dados_coletados: Mapped[dict] = mapped_column(JSONType, default=dict)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizada_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Quando a Sofia já mandou o follow-up automático de lead parado (Frente 2).
    # NULL = ainda não mandou; garante no máximo um follow-up por conversa.
    seguimento_enviado_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Quando a Thainá marcou a cobrança como resolvida (Demanda 4). NULL = ainda
    # pendente; ao marcar, o paciente sai da lista de "pronto pra cobrança".
    cobranca_resolvida_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Quando a Thainá arquivou a conversa: sai da lista padrão do painel, sem
    # apagar nada. NULL = ativa. Mensagem nova do paciente desarquiva sozinha.
    arquivada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Referência de pagamento no Stripe (vincula paciente <-> cobrança). Aceita
    # sub_..., cs_..., cus_..., plink_... ou a URL do link (buy.stripe.com); o
    # painel resolve o status ao vivo na API do Stripe (nada é cacheado aqui).
    stripe_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Quando a Sofia já avisou, depois de escalar, que a equipe vai retornar.
    # Escalar coloca a conversa em modo humano e a Sofia fica muda: quem escrevia
    # "e aí, alguma novidade?" não recebia nada até a Thainá abrir o painel. O
    # aviso sai UMA vez por escalada (repetir seria pior que o silêncio) e é
    # zerado ao devolver a conversa pro bot.
    aviso_escalada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Desconto que a Sofia ofereceu sozinha na mensalidade (tool `oferecer_desconto`).
    # Existe pra ser AUDITÁVEL: desconto é decisão sobre dinheiro recorrente delegada
    # a um modelo, e sem registro o primeiro sinal de que a regra não está sendo
    # respeitada seria a receita do mês. NULL = nunca ofereceu.
    desconto_oferecido_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Valor cheio em reais que a pessoa passaria a pagar (não o percentual): o
    # percentual pode mudar no painel depois, e aí o histórico mentiria.
    desconto_valor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # O que a pessoa disse que tornava o valor inviável, nas palavras dela.
    desconto_motivo: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Quando o cadastro no Hamilton deu certo (inclusive reencontro). É a âncora
    # da pesquisa de linha de base: ela sai a partir de 3h depois daqui (pra não
    # emendar na conversa de acolhimento, que é onde mora a receita) e desiste
    # depois de 5 dias — baseline velho demais deixa de ser baseline.
    # NULL = ainda não cadastrou OU cadastrou antes desta coluna existir. Não há
    # backfill de propósito: assim nenhuma conversa antiga entra na fila da
    # pesquisa de entrada quando isto subir.
    cadastrado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Alerta gerado por uma pesquisa que terminou com sinal ruim (nota baixa,
    # "não combinou", reclamação, ou pedido de continuar com outro terapeuta).
    # NULL = nenhum. Existe porque, sem time de qualidade, o desenho todo seria
    # "coletar e arquivar": um `qualidade_geral = 2` entraria no banco e ninguém
    # saberia. O template do WhatsApp some na rolagem — a fila no painel é o que
    # garante que alguém veja.
    alerta_pesquisa_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # O que disparou o alerta, em texto curto. Snapshot do momento: a `Avaliacao`
    # pode ser editada no Hamilton depois, e a fila precisa mostrar o motivo sem
    # uma chamada de API por linha.
    alerta_pesquisa_motivos: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Quando a Thainá tratou o alerta. Soft-delete, igual à cobrança: some da
    # fila de trabalho, nunca apaga nada, e dá pra reabrir.
    alerta_resolvido_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Pesquisa de satisfação em andamento nesta conversa (Avaliacao do Hamilton).
    # NULL = nenhuma. Enquanto estiver preenchido, o turno do bot roda com o
    # prompt da pesquisa em vez do prompt de acolhimento: a pessoa já é paciente,
    # não é mais um lead a ser qualificado e cadastrado.
    pesquisa_avaliacao_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Quando a pesquisa atual começou. Base pro lembrete (20h) e pro encerramento
    # por prazo (44h) — os dois dentro/à volta da janela de 24h da Meta.
    pesquisa_iniciada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # --- Cobrança da mensalidade (Demanda D) ---
    # Quando a Sofia abordou a cobrança. NUNCA é limpo: é o que garante que ela
    # aborde uma vez só. Diferente da pesquisa (onde quem lembra é o
    # `sofia_enviada_em` da Avaliacao, no Hamilton), aqui não há registro do outro
    # lado — a memória tem que ser local. Também é a base do lembrete.
    cobranca_iniciada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Quando a conversa de cobrança terminou (pagou, escalou, desistiu ou venceu o
    # prazo). Preenchida + `cobranca_iniciada_em` = modo cobrança DESLIGADO; é o
    # par que decide se o turno roda com o prompt de cobrança ou com o de acolhimento.
    cobranca_encerrada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Lembrete único da cobrança. NULL = ainda não lembrou.
    cobranca_lembrete_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Último estado conhecido da cobrança, em texto curto, pra aparecer na fila
    # "Pronto pra cobrança" do /painel/acompanhamento. Existe porque essa fila é a
    # única coisa que a Thainá olha: sem isso ela não distingue "a Sofia já cobrou
    # e a pessoa sumiu" de "a Sofia nunca conseguiu falar" — e trataria as duas igual.
    cobranca_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    # --- Quem está do outro lado: paciente ou terapeuta (services/contato.py) ---
    # O número da Sofia é o mesmo para os dois. Terapeuta que o Hamilton
    # reconhece nem vira conversa, mas os que escaparam (telefone diferente do
    # cadastro, inativo, ou conversa anterior à regra) ficavam na lista iguais a
    # um paciente — e a Sofia os tratava como lead.
    eh_terapeuta: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), index=True
    )
    # Quem decidiu a marca acima: NULL = ninguém conferiu ainda; "hamilton" = a
    # conferência automática; "manual" = alguém clicou no painel. A escolha à
    # mão nunca é desfeita pela conferência.
    contato_conferido_por: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Início de contato pelo painel (Demanda G): a equipe mandou o template de
    # início para alguém que não tinha escrito, ou estava fora da janela de 24h.
    # `respondido_em` garante que só a 1ª resposta abre escalada e alerta.
    contato_iniciado_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    contato_iniciado_por: Mapped[str | None] = mapped_column(String(50), nullable=True)
    contato_respondido_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Quem confirmou, ao adicionar o número à mão, que a pessoa passou o número
    # para a Allos. É o registro do consentimento (Meta e LGPD).
    contato_consentimento_por: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # Nota interna de quem iniciou ("retorno sobre a vaga de quinta"): vai no
    # contexto da escalada quando a pessoa responder. Nunca vai para a pessoa.
    contato_nota: Mapped[str | None] = mapped_column(Text, nullable=True)

    mensagens: Mapped[list["Mensagem"]] = relationship(
        back_populates="conversa", cascade="all, delete-orphan"
    )
    escaladas: Mapped[list["Escalada"]] = relationship(
        back_populates="conversa", cascade="all, delete-orphan"
    )


class Mensagem(Base):
    __tablename__ = "mensagem"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversa_id: Mapped[int] = mapped_column(ForeignKey("conversa.id", ondelete="CASCADE"))
    direcao: Mapped[str] = mapped_column(String(10))  # 'recebida' | 'enviada'
    origem: Mapped[str] = mapped_column(String(30))  # 'paciente' | 'bot' | 'thaina'
    tipo: Mapped[str] = mapped_column(String(20), default="texto")
    texto: Mapped[str | None] = mapped_column(Text, nullable=True)
    whatsapp_message_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Reply (P4): mensagem desta conversa que esta aqui está citando, como o
    # "responder" do WhatsApp. NULL = mensagem solta. Aponta pra `mensagem.id`
    # (não pro wamid) porque é o que o painel precisa pra renderizar a citação.
    responde_a_id: Mapped[int | None] = mapped_column(
        ForeignKey("mensagem.id", ondelete="SET NULL"), nullable=True
    )
    # Atributo 'extra' mapeado pra coluna 'metadata' ('metadata' é reservado no ORM).
    extra: Mapped[dict] = mapped_column("metadata", JSONType, default=dict)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    conversa: Mapped["Conversa"] = relationship(back_populates="mensagens")
    # A mensagem citada. `remote_side` resolve a auto-referência; `lazy="selectin"`
    # porque o painel renderiza a citação junto de cada mensagem.
    responde_a: Mapped["Mensagem | None"] = relationship(
        remote_side=[id], lazy="selectin", foreign_keys=[responde_a_id]
    )
    # Imagem/documento anexo (None pra texto/áudio). `lazy="selectin"` porque o
    # painel sempre lê a lista de mensagens e precisa saber se tem anexo.
    midia: Mapped["Midia | None"] = relationship(
        back_populates="mensagem", cascade="all, delete-orphan", uselist=False, lazy="selectin"
    )

    __table_args__ = (
        Index("idx_mensagem_conversa", "conversa_id", "criada_em"),
        # Idempotência: mesma mensagem da Meta nunca é processada 2x.
        Index(
            "idx_mensagem_whatsapp_id",
            "whatsapp_message_id",
            unique=True,
            postgresql_where=whatsapp_message_id.isnot(None),
            sqlite_where=whatsapp_message_id.isnot(None),
        ),
    )


class Midia(Base):
    """Imagem/documento que o paciente mandou, guardada pra Thainá ver no painel.

    Os bytes ficam aqui (não em disco): o Render recria o filesystem a cada deploy,
    e a URL que a Meta devolve expira em minutos — então baixamos na hora e
    persistimos. Apaga junto com a mensagem (CASCADE), que apaga junto com a
    conversa: o "Reiniciar conversa" continua limpando tudo (LGPD).
    """

    __tablename__ = "midia"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mensagem_id: Mapped[int] = mapped_column(
        ForeignKey("mensagem.id", ondelete="CASCADE"), index=True
    )
    mime: Mapped[str] = mapped_column(String(100))
    nome_arquivo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tamanho: Mapped[int] = mapped_column(Integer)
    # `deferred`: o painel lista mensagens o tempo todo (poll de 5s) e só precisa
    # dos metadados. Os bytes só são carregados por quem acessa `.conteudo`
    # (a rota de download). Sem isso, cada poll arrastaria todos os blobs.
    conteudo: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    mensagem: Mapped["Mensagem"] = relationship(back_populates="midia")


class Configuracao(Base):
    """Valores de negócio editáveis pela Thainá no painel (preço, parcelas...).

    Chave/valor simples; o valor é guardado como texto e convertido no uso.
    """

    __tablename__ = "configuracao"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chave: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    # Text (não String(100)): além dos valores curtos, guarda também os textos
    # dos prompts editáveis no painel, que são grandes.
    valor: Mapped[str] = mapped_column(Text)
    atualizada_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LinkCurto(Base):
    """`allos.org.br/p/k7m2xq` -> a URL do Stripe.

    Mora AQUI e não no banco do site por um motivo: "quem é o paciente X e quanto
    ele paga" é dado financeiro/de saúde, e o dono desse dado já é a Sofia. O site
    fica sendo proxy burro — pergunta e redireciona.

    Por que existe: link de pagamento chegando por WhatsApp de um domínio que a
    pessoa não conhece (`buy.stripe.com`) tem exatamente o formato que as pessoas
    foram treinadas a desconfiar. O ganho é no momento em que ela decide clicar —
    depois do clique o Stripe aparece na barra de qualquer jeito.

    O `slug` é ALEATÓRIO, nunca o nome do paciente: a URL vai pro WhatsApp (é
    encaminhável) e pros logs de Cloudflare e Railway, que não são nossos.
    """

    __tablename__ = "link_curto"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    destino: Mapped[str] = mapped_column(Text)
    # Sem CASCADE e nullable: apagar a conversa ("Reiniciar conversa") não pode
    # matar um link de cobrança que já está no WhatsApp de alguém.
    conversa_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversa.id", ondelete="SET NULL"), nullable=True, index=True
    )
    cliques: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ultimo_clique_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Escalada(Base):
    __tablename__ = "escalada"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversa_id: Mapped[int] = mapped_column(
        ForeignKey("conversa.id", ondelete="CASCADE"), index=True
    )
    motivo: Mapped[str] = mapped_column(String(50))
    contexto: Mapped[str | None] = mapped_column(Text, nullable=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolvida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    conversa: Mapped["Conversa"] = relationship(back_populates="escaladas")


class Usuario(Base):
    """Quem loga no painel e/ou recebe alerta de WhatsApp da Sofia.

    Substitui o PAINEL_USER/PAINEL_PASSWORD fixo do .env: cada pessoa da
    equipe (Thainá, Amanda, quem entrar depois) tem login próprio, e
    `recebe_alertas` decide se o template `alerta_thaina` chega no WhatsApp
    dela. Desligar a flag de alguém de férias não desloga ninguém — só para
    de mandar mensagem; `ativo=False` é o que revoga o acesso ao painel.
    """

    __tablename__ = "usuario"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nome: Mapped[str] = mapped_column(String(100))
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    senha_hash: Mapped[str] = mapped_column(String(255))
    telefone_whatsapp: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Liga/desliga o alerta por WhatsApp desta pessoa, sem mexer no login dela
    # (ex.: Thainá de férias, Amanda cobrindo). Todo mundo com recebe_alertas
    # desligado = a Sofia continua escalando/registrando normalmente, só não
    # manda WhatsApp pra ninguém — o evento fica visível no painel mesmo assim.
    recebe_alertas: Mapped[bool] = mapped_column(default=False)
    # Revoga o acesso ao painel sem apagar o histórico de quem criou o quê.
    ativo: Mapped[bool] = mapped_column(default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MensagemProgramada(Base):
    """Uma mensagem que a Sofia manda sozinha numa data marcada.

    Pedido da Thainá (23/11/2026): o paciente diz "só consigo começar dia 20"
    (férias, salário) e a conversa morre ali, porque ninguém lembra de voltar
    nele no dia 20. Agora a equipe programa na conversa — ou a própria Sofia,
    pela ferramenta `programar_retomada`, quando combina com a pessoa — e o cron
    (`/tasks/lembretes-terapeutas`, a cada 30 min) dispara.

    **Janela de 24h da Meta.** No dia marcado quase nunca há janela aberta, e
    fora dela só sai template. Então: janela aberta → sai o `texto`; fechada →
    sai o template de início de contato (`template_inicio_contato`), e o `texto`
    vira a nota que a Sofia recebe quando a pessoa responder (`retomada_*`), pra
    ela retomar dali. Quem responde é a Sofia; a conversa não muda de modo.
    """

    __tablename__ = "mensagem_programada"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversa_id: Mapped[int] = mapped_column(
        ForeignKey("conversa.id", ondelete="CASCADE"), index=True
    )
    texto: Mapped[str] = mapped_column(Text)
    enviar_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # Quem programou: username do painel, ou "sofia" quando foi a ferramenta.
    criada_por: Mapped[str] = mapped_column(String(50))
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    enviada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # "texto" (janela aberta) ou "template" (janela fechada).
    enviada_como: Mapped[str | None] = mapped_column(String(10), nullable=True)
    cancelada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Última falha de envio (o cron tenta de novo na rodada seguinte).
    erro: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tentativas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Saiu como template: quando a pessoa responder, a Sofia recebe o `texto`
    # como contexto uma vez só. Preenchido quando isso acontece.
    retomada_usada_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PedidoFerias(Base):
    """Um terapeuta pediu férias pela Sofia (ver services/ferias.py).

    Pedido da Thainá (30/11/2026): ela precisa saber, na hora de encaminhar um
    paciente, se o terapeuta vai se ausentar. A Sofia colhe o período e duas
    respostas (conversou com o supervisor? com os pacientes?), e a coordenação
    dá o parecer pelo painel. **O Hamilton não sabe de nada disso**: o pedido
    mora aqui, ligado ao `terapeuta_id` que o Hamilton devolveu ao reconhecer o
    telefone, e é por esse id que a tela de encaminhamento o encontra.
    """

    __tablename__ = "pedido_ferias"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    conversa_id: Mapped[int] = mapped_column(
        ForeignKey("conversa.id", ondelete="CASCADE"), index=True
    )
    # Id do terapeuta no Hamilton. NULL quando a conversa foi marcada à mão como
    # terapeuta e o Hamilton não reconhece o número: o pedido vale, mas não
    # aparece no encaminhamento.
    terapeuta_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    terapeuta_nome: Mapped[str | None] = mapped_column(String(150), nullable=True)
    data_inicio: Mapped[date] = mapped_column(Date)
    data_fim: Mapped[date] = mapped_column(Date)
    conversou_supervisor: Mapped[bool] = mapped_column(Boolean)
    conversou_pacientes: Mapped[bool] = mapped_column(Boolean)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    # "pendente" (esperando parecer), "aprovado" ou "recusado".
    status: Mapped[str] = mapped_column(String(10), default="pendente", index=True)
    # "ferias" ou "recesso" (Thainá, 03/12/2026): mesmo caminho, rótulo diferente.
    tipo: Mapped[str] = mapped_column(String(10), default="ferias", server_default="ferias")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decidido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Username de quem deu o parecer no painel.
    decidido_por: Mapped[str | None] = mapped_column(String(50), nullable=True)


class InscricaoPush(Base):
    """Aparelho de alguém do painel que ativou as notificações (Web Push)."""

    __tablename__ = "inscricao_push"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuario.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(String(255))
    auth: Mapped[str] = mapped_column(String(255))
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
