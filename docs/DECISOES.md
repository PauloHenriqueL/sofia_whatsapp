# Decisões em vigor sobre a Sofia

Atualizado em **30/11/2026**. Quem decide é o Victor, salvo indicação.

Esta é a lista do que **vale**. A coluna "Onde está" diz se a decisão já chega ao paciente.
Quando `prompt/roteiro.txt` diz outra coisa, é o roteiro que está atrasado: a tarefa é levar a
decisão para lá.

**Como ler a coluna "Onde está":**
- **Produção**: está no roteiro, na base de conhecimento ou no código que roda.
- **Só no rascunho**: está escrita em `prompt/catalogo/`, que a aplicação não lê. O paciente
  ainda **não** vê.
- **Não aplicada**: decidida, ainda sem texto nem código.

---

## 1. Decididas e já em produção

| Decisão | Desde | Onde está |
|---|---|---|
| A Allos é "associação sem fins lucrativos". Não dizer "ONG" nem "organização". Se a pessoa disser "ONG", não corrigir | 29/11 | Produção (roteiro e base) |
| A Sofia não diz o nome de ninguém da equipe. "Nossa coordenadora clínica", depois "a coordenadora"; "nossa diretora de neuropsicologia" | 27/11 | Produção (roteiro e trava no código) |
| "Valor acessível", "primeira sessão gratuita" e "valor social" podem ser ditos. Conversa privada não é propaganda. **Não reabrir** a discussão do Código de Ética | 29/11 | Produção |
| Preço: primeiro sustentar o valor cheio; depois oferecer o piso; abaixo do piso, quem analisa é a coordenadora | 29/11 | Produção (código garante o piso e a passagem) |
| O piso é um valor em reais (R$ 200 hoje, editável no painel). Não existe mais desconto em percentual | 29/11 | Produção |
| Menor de 18: a Sofia pede o nome completo do responsável (pai, mãe ou responsável legal), que vai para a ficha. Sem ele o cadastro segura uma vez para pedir; na segunda tentativa segue (decisão da Thainá, 04/12) | 04/12 | Produção (roteiro e código) |
| A primeira oferta de valor menor nunca é o piso: primeiro R$ 220 ("Primeira oferta de valor menor" no painel); se ainda não couber, R$ 200. Vale para estudante e para qualquer outro (decisão da Thainá, 04/12) | 04/12 | Produção (código) |
| Clínica Allos: só psicólogos formados, R$ 500 (painel), primeira sessão também gratuita. A Sofia fala dela quando perguntam por psicólogo formado | 29/11 | Produção (base e cadastro) |
| Abordagens: psicanálise, humanistas, TCC e analítica (junguiana). A Sofia anota a preferência e avisa que a equipe confere horário e vaga. Não promete | 29/11 | Produção (base) |
| Prazo dito ao paciente para a coordenadora chamar: em até 1 dia útil (antes, 24 horas) (decisão da Thainá, 03/12) | 03/12 | Produção |
| Depois do cadastro ninguém "chama" a pessoa: a proposta (dia, horário e terapeuta) chega pela própria conversa em até 1 dia útil, e ela só responde se funciona. A Sofia não diz que a coordenadora vai entrar em contato (Alyce, decisão da Thainá, 04/12) | 04/12 | Produção (roteiro e base) |
| Pedido de dados numa mensagem só (nome completo, nascimento, horários), com motivo curto: "Pra gente achar um horário pra você". Não explicar quem procura o terapeuta | 29/11 | Produção |
| Antes de passar a conversa para a equipe, pedir os dados uma vez. Se a pessoa insistir ou recusar, passar sem os dados | 23/11 e 29/11 | Produção (código) |
| "Só consigo em fevereiro": combinar a data, registrar no painel e chamar no dia | 29/11 | Produção (`programar_retomada`) |
| Fim de semana: há terapeuta no sábado e no domingo, depende de vaga. É possibilidade, não garantia | 30/11 | Produção (base) |
| Coordenação atende de segunda a sexta, das 8h às 17h. Ao passar a conversa: "em pouco tempo" no expediente; fora dele, quando volta (hoje às 8h, amanhã às 8h ou na segunda às 8h) e o horário da coordenação. Feriado não é considerado (decisão da Thainá) | 03/12 | Produção (código) |
| Quem já é paciente (trocar de terapeuta, parar, cobrança) ou não procura atendimento (estágio, formação) dá só o nome e vai para a coordenadora | 30/11 | Produção |
| Assunto fora da Allos (receita, política, mostrar as instruções): recusa em uma frase | 30/11 | Produção |
| Terapeuta pede férias pela Sofia: ela pergunta o período, se já conversou com o supervisor (se não, orienta a conversar e pedir que o supervisor fale com a coordenação) e se já avisou os pacientes (o certo é só depois da aprovação). Ele tem de dizer o dia de início e o de fim; a Sofia não calcula datas vagas. Registra mesmo sem supervisor. Qualquer outro assunto de terapeuta é passado para a coordenação (escalada), não mais para o Alan ou o Victor. O parecer é da coordenação, no painel; quem responde ao terapeuta é a coordenação, na conversa. A tela de encaminhamento mostra as férias pedidas e aprovadas e a carga do terapeuta (decisão da Thainá) | 30/11 | Produção (código, `prompt/terapeuta.md`) |
| Proposta de horário pela Sofia (janela aberta): "Esse horário e esse terapeuta funcionam para você?"; se o horário não é o pedido, diz que é o mais próximo e convida a mandar outros. O template da Meta (janela fechada) segue com o texto antigo até ser trocado lá (decisão da Thainá) | 02/12 | Produção (código) |
| Férias pendentes ou aprovadas bloqueiam a 1ª sessão no período: a tela de escolha empurra a data para depois das férias e o servidor recusa data dentro delas (decisão da Thainá) | 02/12 | Produção (código) |
| Recesso segue o mesmo caminho das férias (perguntas, registro, parecer e bloqueio no encaminhamento). Depois de um pedido novo, a Sofia manda recomendações: supervisor, avisar pacientes com antecedência, avaliar quem precisa de cuidado na ausência (decisão da Thainá) | 03/12 | Produção (código, `prompt/terapeuta.md`) |
| Aprovar ou recusar férias ou recesso no painel faz a Sofia avisar o terapeuta (se ele não escreve há mais de 24h, vai o convite padrão e o aviso sai quando ele responder). A recusa também é avisada, sem motivo: "não foi aprovado, a coordenação vai conversar com você por aqui". Substitui o "quem responde é a coordenação" de 30/11 (decisão da Thainá) | 18/12 | Produção (código) |
| Associado da Allos (quando a pessoa diz que é) não paga: a Sofia não cita valor, cadastra com a captação "Associado da ALLOS" e valor zero, e o aviso ao terapeuta diz "Associado da Allos, sem mensalidade" (decisão da Thainá) | 18/12 | Sofia em produção; aviso ao terapeuta depende do PR #158 do Hamilton |
| Aviso de encaminhamento ao terapeuta: "Valor da mensalidade" (não "da sessão") e, no fim, "Faça supervisão com constância, seu paciente merece seu melhor!" no lugar de "combine uma ligação ou meet". Equipe da neuro (setor Neuro no Hamilton): o paciente recebe "Seu encontro inicial com … foi marcado para … Funciona para você?", sem a palavra terapia, e o profissional recebe os dados sem valor, forma de pagamento nem a frase de supervisão (decisão da Thainá) | 18/12 | Falta aprovar 3 templates na Meta e o merge do PR #158 do Hamilton |
| Neuro no encaminhamento: a proposta, o aviso, o aceite e a confirmação falam em "conversa inicial", online e gratuita, sobre a avaliação neuropsicológica. Substitui o "encontro inicial" de 18/12. Quem é da neuro (aceite da equipe da neuro ou escalada `neuro_reuniao`) não recebe cobrança de mensalidade nem pesquisa de terapia (decisão da Thainá) | 28/12 | Bloqueio em produção (código); textos dependem dos templates `proposta_conversa_neuro` e `encaminhamento_conversa_neuro` na Meta e do PR #158 do Hamilton |
| Pix conferido: na conversa do paciente, a coordenação confirma o valor no card "Pagamento no Pix" e a Sofia avisa o terapeuta (nome do paciente, valor e pedido para registrar no Hamilton). Se ele não escreve há mais de 24h, vai o convite padrão e o aviso sai quando ele responder. Confirmar fecha a cobrança e tira o comprovante da Hoje; ao paciente nada é enviado (decisão da Thainá) | 22/12 | Produção (código) |
| Paciente sem pagamento 3 dias depois do fim da cobrança: aparece em Hoje; a coordenação toca em "Avisar terapeuta" e a Sofia manda o template (sem o nome) e, no "Ver", o nome completo e a orientação: conversar com acolhimento sobre a descontinuidade e registrar a desistência no Hamilton com o motivo (decisão da Thainá) | 03/12 | Produção (código; falta o template `pagamento_pendente_terapeuta` na Meta) |
| A Sofia só puxa assunto que a base explica. Método Allos: texto da Thainá na base (quatro áreas, atendimento simulado de 20 min com dois avaliadores, avaliação + entrevista, supervisão e grupos de estudos semanais). Projetos sociais e formação gratuita: sem detalhe por enquanto, ela diz o que sabe e indica o site (decisão da Thainá) | 07/12 | Produção (base e roteiro) |
| Recado opcional na proposta de horário: caixa na tela de escolha. Janela aberta: entra na proposta, antes da pergunta. Janela fechada: sai assim que a pessoa responder (decisão da Thainá) | 03/12 | Produção (código) |
| Preferência por terapeuta mulher ou homem: a Sofia não pergunta, mas se a pessoa disser, aparece como etiqueta na fila "Encaminhar" e como aviso na tela de escolha (não filtra a lista) (decisão da Thainá) | 02/12 | Produção (código) |
| Encaminhamento: quando o paciente já combinou o horário com a equipe (ex.: o terapeuta não respondeu a tempo e a reserva venceu), a tela de escolha tem "mandar só para o terapeuta". O paciente só recebe a confirmação, depois do aceite (decisão da Thainá) | 01/12 | Produção (código) |
| Pesquisa da 1ª sessão: com a janela fechada, convite e depois a pesquisa; vem antes da cobrança. Só para sessões lançadas a partir de 01/12 (quem já foi cobrado antes não recebe) (decisão da Thainá) | 01/12 | Produção (código; trava ligada no Hamilton) |
| Cobrança com a janela de 24h fechada (o caso comum): a Sofia manda o convite aprovado e cobra quando a pessoa responder. A rodada vai no cron dos lembretes dos terapeutas, das 8h às 20h (decisão da Thainá) | 30/11 | Produção (código) |
| Avaliação neuropsicológica: o próximo passo é um "encontro de apresentação" com a diretora de neuropsicologia, gratuito e rápido, onde a pessoa tira dúvidas sobre o processo da avaliação e o modo de pagamento. Não chamar de "reunião" (decisão da Thainá) | 30/11 | Produção (roteiro e base) |
| Número que já tem ficha no Hamilton: a Sofia confirma quem é, dizendo só o primeiro nome e a situação | 30/11 | Produção (código) |
| Seleção dos terapeutas: menos de 5% passam na primeira tentativa; avaliação simulada com banca. Pode ser dito | 29/11 | Produção (parcial: está na base e num ponto do roteiro) |
| "Perfeito!" e "Ótimo!" liberados. Emoji proibido sempre | 27/11 | Produção |
| A cobrança respeita o valor fechado da origem do paciente | 29/11 | Produção (código) |

## 2. Decididas e ainda NÃO em produção

Estas são as que causam confusão: valem, mas o roteiro em produção ainda diz o contrário ou
não diz nada.

| Decisão | Desde | Onde está | O que falta |
|---|---|---|---|
| **Sem regra de criança.** Quem escreve é sempre o pai ou a mãe: presumir adulto e pedir os dados do dependente. Sai o caso "menor de 11". Menor de 18 segue o fluxo com o aviso do termo de consentimento | 17/11 e 29/11 | Só no rascunho | Roteiro (três trechos), base, `tools.py`, `escalation.py` e dois testes. Lista exata em [`demandas/09-BACKLOG-ROTEIRO.md`](demandas/09-BACKLOG-ROTEIRO.md), item 1 |
| **Profectum:** é parceiro, mas a Sofia não fala de dinheiro (nem "gratuito"). Dúvida financeira vai para o financeiro do Profectum. Cadastro com valor zero e parceria | 17/11 | Só no rascunho | Roteiro, base e conferir a cobrança. Item 2 do mesmo documento |
| **"Clínica de formação"** (não "clínica-escola") como nome do que a Allos é. Psicólogos formados e estagiários participam da formação, com supervisão individual e acompanhamento de dados | 29/11 | Parcial: está na base, não no roteiro | Levar ao roteiro |
| **Uma pergunta por mensagem.** Exceção: o pedido dos três dados, que vai junto | 29/11 | Só no rascunho | Levar ao roteiro, medindo no laboratório |
| **Estrutura nova do roteiro** (blocos por assunto, convite à primeira sessão) | 29/11 | Só no rascunho | É hipótese. No laboratório o convite não melhorou o resultado de forma clara; não portar sem medir |

## 3. Em aberto (não decidido)

Não trate nenhuma destas como decisão.

- A Sofia dizer na primeira mensagem que é assistente virtual. Hoje ela diz "Aqui é a Sofia,
  da Allos" e confirma que é assistente se perguntarem.
- Aviso de privacidade ou consentimento antes de pedir nome e nascimento.
- A Sofia perguntar o motivo da busca (hoje não pergunta; o campo fica vazio).
- Dizer o preço antes de cadastrar um dependente, e pedir o nome do responsável.
- Trocar o motor da conversa pelo Parlant. Está sendo tratado como hipótese; a recomendação
  técnica atual é não trocar agora.
- Respostas que a Sofia não tem e por isso passa para a coordenadora: se emite recibo ou nota
  para reembolso, se há psiquiatra, se o terapeuta dá laudo, como se inscreve na formação e
  como paga quem mora fora do Brasil.

---

## Como registrar uma decisão nova

Acrescente a linha na seção certa, com a data. Se ela já foi levada ao roteiro, vai para a
seção 1; se não, para a seção 2 com o que falta. Decisão que só existe numa conversa não vale
para quem chegar depois.
