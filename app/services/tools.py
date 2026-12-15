"""Definições das ferramentas (function calling) expostas ao LLM.

Schemas conforme docs/referencia/sofia_briefing.md. Os handlers ficam na orquestração do
turno (router webhook) e nos serviços (escalation; Hamilton entra no Passo 6).
"""

CADASTRAR_PACIENTE = "cadastrar_paciente"
ESCALAR_PARA_THAINA = "escalar_para_thaina"
OFERECER_DESCONTO = "oferecer_desconto"
PROGRAMAR_RETOMADA = "programar_retomada"
REGISTRAR_RESPOSTA_PESQUISA = "registrar_resposta_pesquisa"
REGISTRAR_FORMA_PAGAMENTO = "registrar_forma_pagamento"
RESPONDER_PROPOSTA = "responder_proposta"
REGISTRAR_MOTIVO_RECUSA = "registrar_motivo_recusa"
REGISTRAR_PEDIDO_FERIAS = "registrar_pedido_ferias"
PASSAR_PARA_COORDENACAO = "passar_para_coordenacao"

# Campos que a tool da pesquisa aceita gravar, e o tipo de cada um. É allowlist:
# nome fora daqui é descartado, porque o modelo escolhe o `campo` e um typo dele
# não pode virar 400 no Hamilton nem dado no lugar errado.
#
# Só numéricos e booleanos. Texto (`feedback_livre`, `motivo_encerramento`)
# continua saindo da extração no fim: errar texto custa pouco, e forçar uma tool
# pra texto longo atrapalha a conversa.
CAMPOS_PESQUISA_NOTA = (
    "individual",  # ORS 1 — bem-estar pessoal
    "interpessoal",  # ORS 2 — relacionamentos próximos
    "social",  # ORS 3 — convívio no dia a dia
    "geral",  # ORS 4 — estado geral
    "qualidade_geral",  # nota do TERAPEUTA (campo reusado no Hamilton)
    "nota_indicacao",  # NPS Allos
    "nota_sofia",  # acolhimento/encaminhamento feito pela Sofia
)
CAMPOS_PESQUISA_BOOLEANO = (
    "continuar_terapeuta",  # encaixe com o terapeuta
    "continuar_allos",  # reoferta no encerramento
    "consentimento_paciente",
)
CAMPOS_PESQUISA = CAMPOS_PESQUISA_NOTA + CAMPOS_PESQUISA_BOOLEANO

# Motivos válidos de escalada via LLM. 'audio_recebido' não entra aqui porque
# é detectado em código (Passo 5+), não escolhido pelo modelo.
MOTIVOS_ESCALADA = [
    "pedido_humano",
    "neuro_reuniao",
    "preco",
    "prefeitura",
    "gratuidade",
    # `presencial` SAIU: pedir presencial não é caso de humano. A Sofia segue o
    # fluxo normal, cadastra, e registra o pedido em `observacoes` — que é o que
    # a coordenação lê na hora do match, que é exatamente quando a informação
    # importa. Escalar tirava a pessoa do fluxo e a punha em modo humano por um
    # pedido que não precisa de decisão. O rótulo continua abaixo por causa das
    # escaladas antigas já gravadas no banco.
    "menor_11",
    "crise",
    # Quem já é atendido e quer trocar de terapeuta, parar, remarcar ou tratar
    # de cobrança; e quem não procura atendimento (formação, estágio, parceria).
    # Os dois existem para a Sofia não pedir nascimento e horários a quem não
    # vai ser cadastrado: no laboratório de 29/11/2026 ela pediu "horários
    # livres na semana" a quem queria cancelar a mensalidade.
    "ja_paciente",
    "nao_e_paciente",
    "outro",
]

# Rótulos legíveis pra Thainá, usados no texto do alerta (template alerta_thaina).
# Inclui 'audio_recebido' e 'anexo_recebido', detectados em código (não escolhidos
# pelo modelo) — por isso não aparecem em MOTIVOS_ESCALADA.
MOTIVO_LABELS = {
    "pedido_humano": "pediu pra falar com uma pessoa",
    "neuro_reuniao": "avaliação neuropsicológica",
    "loop_automatico": "conversa travada: parece outro robô do outro lado",
    "falha_ia": "a IA da Sofia não respondeu (OpenAI fora ou sem crédito)",
    "preco": "dúvida ou objeção sobre o preço",
    "prefeitura": "mencionou prefeitura / convênio municipal",
    "gratuidade": "não tem como pagar (gratuidade)",
    "presencial": "quer atendimento presencial",
    "menor_11": "paciente menor de 11 anos (online inviável)",
    "crise": "CRISE / risco — prioridade máxima",
    "ja_paciente": "já é paciente: troca, encerramento, remarcação ou cobrança",
    "nao_e_paciente": "não procura atendimento (formação, estágio, parceria)",
    # Não diz mais "a Sofia não transcreve": com `transcrever_audio` ligado ela
    # transcreve e responde em texto, e só cai aqui quando a transcrição falha.
    "audio_recebido": "mandou um áudio que não deu pra entender",
    "anexo_recebido": "mandou uma imagem ou documento (veja no painel)",
    "outro": "outro (ver contexto)",
    # Da Sofia-2 (`sofia2/coordenadora.MOTIVOS`), além dos de cima.
    "devolucao": "pediu a devolução da primeira mensalidade",
    "horario_tres_buscas": "não achou horário em três buscas",
    "audio_sem_transcricao": "mandou um áudio que não deu para abrir",
    # Não é tool do modelo: abre quando alguém responde ao contato que a equipe
    # iniciou pelo painel (services/inicio_contato.py).
    "respondeu_contato": "respondeu ao contato que a equipe iniciou",
    # Conversa de TERAPEUTA (services/ferias.py): tudo o que não é pedido de
    # férias vai para a coordenação. O assunto fica no contexto da escalada,
    # não no alerta (pode citar paciente).
    "terapeuta_assunto": "terapeuta quer falar com a coordenação (assunto no painel)",
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": CADASTRAR_PACIENTE,
            "description": (
                "Cadastrar o paciente no sistema Hamilton quando todos os "
                "dados necessários foram coletados"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "nome_completo": {"type": "string"},
                    "data_nascimento": {
                        "type": "string",
                        "description": "Formato YYYY-MM-DD",
                    },
                    "telefone_contato": {"type": "string"},
                    "telefone_apoio": {
                        "type": "string",
                        "description": "Contato de emergência (familiar/referência), opcional",
                    },
                    "endereco": {
                        "type": "string",
                        "description": "Bairro e cidade",
                    },
                    "cep": {"type": "string", "description": "CEP (opcional)"},
                    "horarios_disponiveis": {"type": "string"},
                    "preferencia_terapeuta": {"type": "string"},
                    "motivo_busca": {"type": "string"},
                    "como_conheceu": {
                        "type": "string",
                        "description": (
                            "Como a pessoa disse que conheceu a Allos, literal "
                            "(ex.: 'Instagram', 'indicação de uma amiga', 'Google'). Opcional."
                        ),
                    },
                    "captacao_id": {
                        "type": "integer",
                        "description": (
                            "ID da captação (origem) da lista de origens fornecida no "
                            "system prompt, escolhido a partir do que a pessoa contou. "
                            "Se nenhuma opção da lista corresponder claramente ao que "
                            "ela disse, ou se ela não souber dizer, use o ID da origem "
                            "'Não sei': captação errada é pior que 'Não sei'. Nunca "
                            "invente um ID."
                        ),
                    },
                    "is_parceria": {
                        "type": "boolean",
                        "description": (
                            "true somente quando a pessoa é funcionária de uma "
                            "prefeitura/órgão conveniado e confirmou isso. Nesse caso o "
                            "atendimento é custeado pelo parceiro e a pessoa não paga nada."
                        ),
                    },
                    "vinculo_parceria": {
                        "type": "string",
                        "description": (
                            "Registro da declaração de vínculo com o parceiro, quando "
                            "houver (ex.: 'Declarou ser servidor da Prefeitura de "
                            "Materlândia'). Opcional."
                        ),
                    },
                    "nome_responsavel": {
                        "type": "string",
                        "description": (
                            "Nome completo do pai, mãe ou responsável legal. Obrigatório "
                            "quando o paciente tem menos de 18 anos (pode ser quem está "
                            "escrevendo). Omita para maiores de idade."
                        ),
                    },
                    "quem_fala": {
                        "type": "string",
                        "enum": ["paciente", "acompanhante"],
                        "description": (
                            "Quem está escrevendo neste WhatsApp: 'paciente' se é a "
                            "própria pessoa que vai ser atendida, 'acompanhante' se é "
                            "mãe, pai, responsável, cônjuge ou outra pessoa cuidando "
                            "do contato. Use o que ficou claro na conversa; OMITA se "
                            "não ficou. Isso decide se a pesquisa pode perguntar à "
                            "pessoa como ELA se sente — um acompanhante não tem como "
                            "responder isso por ela."
                        ),
                    },
                    "clinica_allos": {
                        "type": "boolean",
                        "description": (
                            "true SÓ quando a pessoa escolheu, com todas as letras, ser "
                            "atendida na Clínica Allos (só psicólogos formados, mensalidade "
                            "maior), depois de você ter dito o valor. Na dúvida, OMITA: o "
                            "padrão é a clínica de formação. Decide quanto ela vai pagar."
                        ),
                    },
                    "urgente": {
                        "type": "boolean",
                        "description": (
                            "true quando a pessoa disse que é urgente ou contou um "
                            "sofrimento agudo (luto recente, violência, 'não estou dando "
                            "conta'), SEM risco de vida — risco de vida é crise, e crise "
                            "não cadastra. Com true, ela não recebe a pesquisa de entrada."
                        ),
                    },
                    "observacoes": {
                        "type": "string",
                        "description": (
                            "Observações livres: qualquer info relevante que a pessoa "
                            "mencionar e que ajude a coordenadora/o terapeuta (preferências mais "
                            "detalhadas sobre o terapeuta, contexto do que busca, questões "
                            "ou sensibilidades específicas). Resumo curto e factual, sem "
                            "interpretar clinicamente. Opcional."
                        ),
                    },
                },
                # Mínimo pra registrar um lead. O resto a Thainá completa depois
                # no Hamilton (botão "Completar" no painel). Mantido alinhado ao
                # prompt: não forçar o modelo a inventar endereço/telefone/horário
                # só pra satisfazer o schema (era a origem do bug do "[SEU_NÚMERO]").
                "required": [
                    "nome_completo",
                    "data_nascimento",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": ESCALAR_PARA_THAINA,
            "description": (
                "Escalar a conversa pra coordenadora clínica (uma pessoa) em casos "
                "específicos. Mande junto os dados que a pessoa já passou: eles vão "
                "pra ficha que a coordenadora vê ao abrir a conversa. Se faltar nome "
                "completo, data de nascimento ou horários, a primeira chamada NÃO "
                "escala: volta `faltam_dados`, e você pede o que falta numa mensagem "
                "só. Na chamada seguinte ela escala com o que houver. Em crise, "
                "escala na hora."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "motivo": {"type": "string", "enum": MOTIVOS_ESCALADA},
                    "contexto": {
                        "type": "string",
                        "description": (
                            "Resumo curto do que aconteceu pra coordenadora saber o contexto"
                        ),
                    },
                    "nome_completo": {
                        "type": "string",
                        "description": "Nome completo de quem vai ser atendido, se já foi dito.",
                    },
                    "data_nascimento": {
                        "type": "string",
                        "description": "Formato YYYY-MM-DD, se já foi dita.",
                    },
                    "horarios_disponiveis": {
                        "type": "string",
                        "description": "Horários livres na semana, se já foram ditos.",
                    },
                    "telefone_contato": {
                        "type": "string",
                        "description": (
                            "Telefone de quem vai ser atendido, só se for diferente "
                            "deste WhatsApp (ex.: a mãe escrevendo pelo filho). Com "
                            "DDI (+351...) se for de fora do Brasil."
                        ),
                    },
                    "recusou_passar_dados": {
                        "type": "boolean",
                        "description": (
                            "true só quando a pessoa disse com todas as letras que não "
                            "quer passar os dados. Pedir pra falar com uma pessoa NÃO é "
                            "recusar."
                        ),
                    },
                },
                "required": ["motivo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": OFERECER_DESCONTO,
            "description": (
                "Pedir autorização pra oferecer uma mensalidade menor na terapia, "
                "quando o valor cheio é um impeditivo real pra pessoa começar. Chame "
                "SÓ depois de já ter sustentado o valor, ou quando ela disser de forma "
                "explícita que não tem como pagar. Você NÃO escolhe o valor: esta "
                "ferramenta devolve quanto você pode oferecer, ou manda passar o caso "
                "pra coordenadora. Nunca invente um valor nem prometa valor menor antes "
                "de chamá-la. Se ela disser que o valor oferecido ainda não cabe, chame de "
                "novo: a ferramenta diz se há um valor menor. Não use quando o problema dela é a DATA (só consegue a "
                "partir de tal mês): aí é `programar_retomada`. Vale só pra terapia; na "
                "avaliação neuropsicológica quem trata valor é a diretora de neuropsicologia, na reunião."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "motivo": {
                        "type": "string",
                        "description": (
                            "O que a pessoa disse que torna o valor inviável, nas "
                            "palavras dela (ex.: 'está desempregada desde março'). "
                            "Fica registrado pra coordenação."
                        ),
                    },
                    "valor_que_ela_consegue": {
                        "type": "integer",
                        "description": (
                            "Só se a pessoa DISSE quanto consegue pagar por mês, em "
                            "reais (ex.: 100). Nunca pergunte isso a ela: se não disse, "
                            "omita."
                        ),
                    },
                },
                "required": ["motivo"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": PROGRAMAR_RETOMADA,
            "description": (
                "Combinar de chamar a pessoa de volta numa data: você manda a mensagem "
                "sozinha nesse dia, e o combinado aparece no painel da equipe. Use sempre "
                "que ela disser que só consegue mais pra frente ('mês que vem', 'em "
                "fevereiro', 'depois do dia 10', 'quando eu voltar de viagem') e não quiser "
                "deixar tudo pronto agora. Se ela mesma pediu pra ser chamada ou avisada "
                "('me avisa em fevereiro'), isso já é o sim: chame a ferramenta neste "
                "turno. Se não pediu, pergunte antes ('posso te chamar no dia 5 de "
                "fevereiro?') e chame quando ela topar. NUNCA diga que vai chamar ou avisar "
                "sem chamar esta ferramenta, e nunca diga que não consegue: consegue. Não "
                "use pra quem já está cadastrado nem pra adiar o que dá pra fazer hoje."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "data": {
                        "type": "string",
                        "description": (
                            "O dia combinado, AAAA-MM-DD (depois de hoje). Se ela disse só "
                            "o mês, mande AAAA-MM: fica no dia 5 daquele mês."
                        ),
                    },
                    "mensagem": {
                        "type": "string",
                        "description": (
                            "O que você vai dizer nesse dia, curto e pelo nome dela, "
                            "retomando o combinado. Ex.: 'Oi, Ana! Como combinamos, passando "
                            "pra gente deixar tudo pronto pra você começar a terapia.'"
                        ),
                    },
                },
                "required": ["data", "mensagem"],
            },
        },
    },
]

# A escalada é a única ferramenta compartilhada pelos três modos (acolhimento,
# pesquisa e cobrança). Definida uma vez e reusada: são regras de segurança, e
# duplicar o schema abriria espaço pros modos divergirem no que é escalável.
_TOOL_ESCALAR = TOOLS[1]

# Ferramentas do MODO PESQUISA. Não entram em TOOLS: durante a pesquisa a pessoa
# já é paciente, e oferecer `cadastrar_paciente` ali seria convidar o modelo a
# recadastrar quem já está cadastrado.
#
# `escalar_para_thaina` está aqui por causa de um bug real: o prompt da pesquisa
# manda a Sofia dizer "vou avisar a Thainá agora" diante de sinal de crise, mas
# sem a ferramenta **nenhuma escalada era registrada e nenhum alerta era
# disparado** — ela prometia acionar um humano e ninguém era acionado.
TOOLS_PESQUISA = [
    _TOOL_ESCALAR,
    {
        "type": "function",
        "function": {
            "name": REGISTRAR_RESPOSTA_PESQUISA,
            "description": (
                "Registrar UMA resposta numérica ou de sim/não que o paciente "
                "acabou de dar na pesquisa. Chame esta ferramenta assim que "
                "receber cada resposta, antes de fazer a próxima pergunta. "
                "Nunca chame para uma pergunta que o paciente ainda não "
                "respondeu, e nunca invente um valor."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "campo": {
                        "type": "string",
                        "enum": list(CAMPOS_PESQUISA),
                        "description": "Qual pergunta do roteiro o paciente respondeu.",
                    },
                    "valor": {
                        "type": ["integer", "boolean"],
                        "description": (
                            "Nota inteira de 0 a 10 para os campos de nota, ou "
                            "true/false para os campos de sim/não. Se o paciente "
                            "respondeu em palavras e não deu um número, NÃO chame "
                            "esta ferramenta."
                        ),
                    },
                },
                "required": ["campo", "valor"],
            },
        },
    },
]

# Ferramentas do MODO COBRANÇA (Demanda D). `oferecer_desconto` NÃO entra: negociar
# preço no meio de uma cobrança é exatamente o que os prompts proíbem, e deixar a
# ferramenta disponível seria convidar o modelo a fazer isso. Quem não pode pagar
# vira escalada (`gratuidade`), que é uma decisão humana.
TOOLS_COBRANCA = [
    _TOOL_ESCALAR,
    {
        "type": "function",
        "function": {
            "name": REGISTRAR_FORMA_PAGAMENTO,
            "description": (
                "Registrar como a pessoa decidiu pagar, assim que ela disser. Serve "
                "pra coordenadora saber, no painel, de quem esperar comprovante (Pix) e "
                "quem já resolveu no cartão. Chame uma vez, quando a escolha ficar "
                "clara; se ela mudar de ideia depois, chame de novo com o valor novo. "
                "Não chame antes de a pessoa escolher — 'vou ver' não é escolha."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "forma": {
                        "type": "string",
                        "enum": ["cartao", "pix", "indefinido"],
                        "description": (
                            "'cartao' se ela vai pagar pelo link, 'pix' se vai fazer "
                            "o Pix e mandar o comprovante, 'indefinido' se ela ficou "
                            "de decidir depois."
                        ),
                    },
                },
                "required": ["forma"],
            },
        },
    },
]


# Ferramentas do ENCAMINHAMENTO, para a resposta ESCRITA à proposta de horário
# (18/11/2026). Não entram em TOOLS: só existem enquanto há uma proposta
# esperando resposta (ou uma recusa esperando o porquê) — ver
# `webhook._ferramentas_do_turno`. Fora disso, um "não" qualquer da pessoa
# viraria recusa de uma proposta que nem existe.
TOOL_RESPONDER_PROPOSTA = {
    "type": "function",
    "function": {
        "name": RESPONDER_PROPOSTA,
        "description": (
            "Registrar a resposta da pessoa à proposta de horário que a equipe mandou "
            "(terapeuta + dia e hora da primeira sessão). Chame quando ela disser com "
            "clareza que ACEITA ('pode ser', 'fechado', 'combinado') ou que NÃO QUER "
            "aquela proposta ('esse dia não dá', 'prefiro outro horário', 'não quero'). "
            "Tem o mesmo efeito dos botões da proposta. NÃO chame para dúvida sobre a "
            "proposta ('é online?', 'quem é?'): responda a dúvida e deixe ela decidir. "
            "Recusa NUNCA é motivo para escalar pra coordenadora: a equipe já é avisada por aqui."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "aceitou": {"type": "boolean"},
                "opcao": {
                    "type": "integer",
                    "enum": [1, 2],
                    "description": (
                        "Só quando a equipe mandou DUAS opções: o número da opção que ela "
                        "escolheu (ou recusou). Se ela recusar as duas, não mande. Se não "
                        "der para saber qual, pergunte antes de chamar."
                    ),
                },
                "motivo": {
                    "type": "string",
                    "description": (
                        "Na recusa: o que não serviu, nas palavras dela, se ela já disse "
                        "(ex.: 'quarta à noite não consigo'). Vazio se não disse."
                    ),
                },
            },
            "required": ["aceitou"],
        },
    },
}

TOOL_REGISTRAR_MOTIVO_RECUSA = {
    "type": "function",
    "function": {
        "name": REGISTRAR_MOTIVO_RECUSA,
        "description": (
            "A pessoa recusou a proposta de horário e agora contou o que não serviu. "
            "Registra o motivo para a equipe escolher a próxima proposta. Chame só "
            "quando ela de fato explicar o porquê."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "motivo": {"type": "string", "description": "O motivo, nas palavras dela."},
            },
            "required": ["motivo"],
        },
    },
}


# Ferramentas da conversa com TERAPEUTA (30/11/2026, ver services/ferias.py). Lista
# própria e curta de propósito: terapeuta não é lead, e nenhuma ferramenta de
# paciente (cadastro, desconto, a escalada que pede nascimento) pode aparecer
# para o modelo aqui.
TOOLS_TERAPEUTA = [
    {
        "type": "function",
        "function": {
            "name": REGISTRAR_PEDIDO_FERIAS,
            "description": (
                "Registrar o pedido de férias deste terapeuta para a coordenação dar o "
                "parecer. Chame só com as três respostas: o dia de início e o dia de fim "
                "que ELE escreveu, se ele conversou com o supervisor e se conversou com os "
                "pacientes. Se ele já tem um pedido esperando parecer, chamar de novo "
                "ATUALIZA esse pedido (use para mudar as datas). NUNCA diga que registrou "
                "sem chamar esta ferramenta."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "data_inicio": {
                        "type": "string",
                        "description": "Primeiro dia de férias, como ele escreveu, AAAA-MM-DD.",
                    },
                    "data_fim": {
                        "type": "string",
                        "description": (
                            "Último dia de férias (não o dia da volta), como ele escreveu, "
                            "AAAA-MM-DD."
                        ),
                    },
                    "conversou_supervisor": {
                        "type": "boolean",
                        "description": "Se ele já conversou com o supervisor sobre as férias.",
                    },
                    "conversou_pacientes": {
                        "type": "boolean",
                        "description": "Se ele já avisou os pacientes sobre as férias.",
                    },
                    "observacao": {
                        "type": "string",
                        "description": (
                            "Opcional. O que ele contou que ajuda a coordenação a decidir, "
                            "nas palavras dele. Vazio se não contou nada."
                        ),
                    },
                    "tipo": {
                        "type": "string",
                        "enum": ["ferias", "recesso"],
                        "description": "'recesso' se ele falou em recesso; senão 'ferias'.",
                    },
                },
                "required": [
                    "data_inicio",
                    "data_fim",
                    "conversou_supervisor",
                    "conversou_pacientes",
                ],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": PASSAR_PARA_COORDENACAO,
            "description": (
                "Passar a conversa para a coordenação clínica (uma pessoa) quando o "
                "terapeuta trouxer qualquer assunto que não seja pedir férias ou mudar as "
                "datas de um pedido que ainda espera parecer: agenda, paciente, pagamento, "
                "encaminhamento, desistir das férias, pedido que já teve parecer, dúvida, "
                "ou se ele pedir para falar com alguém. A coordenação assume esta conversa "
                "e responde por aqui. NUNCA diga que passou sem chamar esta ferramenta."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "assunto": {
                        "type": "string",
                        "description": (
                            "Resumo curto do que ele quer, para a coordenação abrir a "
                            "conversa já sabendo."
                        ),
                    },
                },
                "required": ["assunto"],
            },
        },
    },
]
