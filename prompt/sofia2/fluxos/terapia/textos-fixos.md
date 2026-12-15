# Sofia · terapia · textos fixos

Tudo o que a Sofia manda pronto no fluxo de terapia, na ordem em que a pessoa recebe. O sistema manda cada texto no momento descrito em "Quando"; a lógica completa (prazos, condições, o que cada botão faz) está na especificação da terapia, e o que o modelo escreve está nos prompts. Os argumentos do pitch e das objeções, que também são textos fixos, ficam no banco de argumentos (`argumentos.md`), porque têm filtros e ordem.

**Como ler cada texto**

- O nome (`grupo.nome`) é o identificador que o código usa. Se um nome mudar, muda aqui e no código.
- **Quando:** em que momento sai. **Botões:** entre colchetes, até 3, com no máximo 20 caracteres cada; lista do WhatsApp, até 10 opções. **Modelo da Meta:** o texto sai fora da janela de 24 h e precisa de aprovação da Meta.
- Marcadores entre chaves duplas, como `{{nome}}`. Valores, links e prazos vêm do painel; os textos mostram os valores de hoje (tabela no fim).
- Negrito do WhatsApp entre asteriscos: `*Clínica Allos*`.
- **Versões:** quando um texto tem mais de uma versão, cada uma tem nome próprio, e o código escolhe. A mais comum é a "sem frase": a ideia de que a Sofia ajuda a escolher mesmo fora da Allos chega à mesma pessoa no máximo duas vezes, contando todas as conversas; com duas, sai a versão sem a frase.
- **A escrever:** texto que ainda falta, com o que ele precisa ter. Escreve-se aqui mesmo, no lugar dele.
- **A revisar na implementação:** texto que Claude escreveu sem a revisão do Alan; é revisto com ele na implementação (`o-que-falta.md`).

---

## 1. Aviso de IA e escolha (etapa 3)

### `aviso.ia`

**Quando:** depois da identificação, só no fluxo de terapia. Primeira bolha do aviso.

> Antes de seguir: eu sou uma inteligência artificial. Como a Allos leva a sério os seus dados, você tem a opção de não me contar nada sensível. Os detalhes estão aqui: {{link_detalhes}}

### `aviso.escolha`

**Quando:** logo depois de `aviso.ia`. É a escolha que o Alan escreveu no começo da refação (com a frase dele e o "exclusivamente"), só com a promessa atualizada para o que foi decidido depois: o que a pessoa conta serve para escolher a melhor opção e quem vai atender. A descrição de [Só pelo horário] anuncia o contato depois da primeira sessão (resultado da LGPD: é esse texto que avisa desse contato). Quando a terapia é para outra pessoa, "um pouco sobre você" vira "um pouco sobre a pessoa que vai fazer terapia", e "quem vai te atender", "quem vai atender".
**Botões:** [Pode perguntar] [Só pelo horário] [Não entendi]

> Pra eu encontrar o terapeuta certo, você pode escolher entre duas opções:
>
> *Pode perguntar:* você me conta um pouco sobre você, e eu uso isso exclusivamente pra te ajudar a escolher a melhor opção e quem vai te atender.
>
> *Só pelo horário:* você não precisa contar nada. Eu procuro alguém da equipe com horário que bata com o seu e, depois da primeira sessão, te pergunto como foi.
>
> Qual você prefere?

### `aviso.nao_entendi`

**Quando:** depois de [Não entendi]. Um segundo toque em [Não entendi] passa a vez ao modelo, com o prompt de voz e o do aviso (`prompts/aviso.md`), que explica com as próprias palavras, em uma ou duas frases, e devolve a escolha com os mesmos botões. Quando a terapia é para outra pessoa, "o que te traz" vira "o que está acontecendo com ela", e "quem vai te atender", "quem vai atender".
**Botões:** [Pode perguntar] [Só pelo horário] [Não entendi]

> Sem problema. Se você tocar em *Pode perguntar*, eu te faço umas perguntas rápidas sobre o que te traz e sobre o que é importante pra você em quem vai te atender. Se tocar em *Só pelo horário*, eu não pergunto nada disso e procuro alguém pelo horário que você tem. Qual você prefere?

---

## 2. Descoberta (etapa 4)

O resto da descoberta é escrito pelo modelo (prompt da descoberta). O texto das perguntas de nota é idêntico na descoberta e aos 60 dias: mudá-lo quebra a comparação.

### `descoberta.nota_geral`

**Quando:** logo depois do toque em [Pode perguntar], só quando a terapia é para quem escreve. Com a lista de 1 a 10.

> Combinado. Pra começar: no geral, de 1 (muito mal) a 10 (muito bem), como você tem se sentido nessa última semana?

### `descoberta.formulacao`

**Quando:** o modelo chama `confirmar_formulacao`. O texto é do modelo; o sistema acrescenta os botões.
**Botões:** [É isso] [Não é bem isso]

### `descoberta.nota_problema`

**Quando:** com a formulação registrada, só quando a terapia é para quem escreve. Com a lista de 1 a 10.

> De 1 (nada) a 10 (muito), quanto isso te afetou nessa última semana?

### `descoberta.ponte`

**Quando:** fecha a descoberta, sempre igual, para si ou para outra pessoa, no lugar da ponte escrita pelo modelo (decisão de 15/12). A apresentação vem logo depois.

> Com isso, já tenho uma noção de quem na equipe faz mais sentido, mas antes vou te contar rapidinho quem somos:

---

## 3. Mensagem de preço (a qualquer momento)

### `preco.na_apresentacao`

**Quando:** a pessoa pergunta o preço durante a apresentação, quando a decisão vem logo em seguida.

> A mensalidade é R$ 250, uns R$ 60 por sessão. E temos uma opção pra quem quer garantir um dos terapeutas mais bem avaliados. Já te explico direitinho.

### `preco.antes_da_apresentacao`

**Quando:** a pessoa pergunta o preço antes da apresentação. Depois, a conversa segue na etapa em que estava.

> A mensalidade é R$ 250, uns R$ 60 por sessão. E temos opções pra quem precisa de um valor menor e pra quem quer garantir um dos terapeutas mais bem avaliados. Daqui a pouco te explico direitinho. Antes, quero entender o que você procura, pra te ajudar a escolher.

### `preco.valores`

**Quando:** depois da decisão, quando a pessoa pergunta quanto é ou quanto fica por sessão (`enviar_valores`, no prompt das objeções e no de pagamento, dados e horário). Nos valores que a pessoa viu.

> Na Clínica Allos, a mensalidade é R$ 500, uns R$ 120 por sessão. Na clínica-escola, R$ 250, uns R$ 60 por sessão.

### `preco.valores_faixa` · a revisar na implementação

**Quando:** no lugar de `preco.valores`, para quem já tem uma faixa (no pagamento, e nas faixas depois da vaga aberta), pelo `enviar_valores`. É a frase do `faixas.tem_vaga`, com o valor por sessão.

> Na clínica-escola, fica R$ {{faixa}} por mês pra você, uns R$ {{sessão da faixa}} por sessão.

---

## 4. Apresentação (etapa 5)

### `apresentacao`

**Quando:** depois da ponte da descoberta, ou logo depois de [Só pelo horário]. Duas bolhas, e a decisão vem logo depois. É o texto que o Alan escreveu no começo da refação, nas palavras dele: só a digitação e a pontuação foram corrigidas. Duas coisas vieram depois. A frase sobre quem avalia e quem passa para a Clínica Allos foi trazida da versão que veio antes, porque o Alan deixou trazer elementos dela, e ele a aprovou. E a frase do Google, que também é do Alan, fecha a bolha 2 e sai quando o interruptor dela estiver desligado no painel (fato 33).

Bolha 1:

> A Allos é uma associação sem fins lucrativos, com sede em Belo Horizonte, cuja missão é pesquisar o que torna clínicos excelentes. Não só o ensino é gratuito, mas todos os alunos recebem bolsa para estudar, o que nos permite ser exigentes de verdade com quem atende.
>
> Currículo aqui conta pouco: atende quem mostrou, na prática, que atende bem. Nossos processos seletivos têm mais de 300 candidatos por vaga, e contamos com acompanhamento de desempenho e supervisões individuais. Os pacientes e os supervisores avaliam cada terapeuta: quem é mal avaliado sai da equipe, e quem acumula boas avaliações passa a atender também na Clínica Allos.

Bolha 2:

> Nunca recebemos, de um paciente, uma nota no Google que não fosse 5 estrelas. Dá uma olhada: {{link_google_notas}}

### `apresentacao.ver_opcoes`

**Quando:** logo depois da apresentação (decisão de 15/12). A escolha da clínica (`decisao.escolha`) só sai depois do toque.
**Botões:** [Quero ver as opções]

> Quer ver as opções e os valores?

O que o texto faz, para quem for mexer nele: diz o que a Allos é e por que ela pode ser exigente com quem atende, antes do preço; e põe todo mundo no mesmo pé, sem fazer a clínica-escola parecer pior: quem é bem avaliado atende "também" na Clínica Allos. Seleção e Google ficam reservados para a apresentação (não entram nas objeções). A avaliação dos pacientes e o desempenho também voltam em duas respostas das objeções (`avaliacao_ruim_sai` e `desempenho_nao_diploma`), que o Alan manteve. A troca de terapeuta e a devolução ficam para a decisão, que vem logo depois.

---

## 5. Decisão e retomadas (etapa 6)

### `decisao.escolha`

**Quando:** logo depois da apresentação. Até a playlist existir, vai a versão sem a frase dos vídeos ("Dá pra ver como eles atendem..."); quando ela existir, a equipe liga o interruptor dos vídeos no painel e a frase volta (fato 37).
**Botões:** [Clínica Allos] [Clínica-escola] [Opções fora da Allos]

> Você pode escolher entre duas clínicas:
>
> *Clínica Allos* · R$ 500 por mês, uns R$ 120 por sessão
> Aqui você garante que quem te atende é professor, supervisor ou um dos mais bem avaliados pelos pacientes entre os estagiários e os alunos da nossa pós-graduação. Dá pra ver como eles atendem, em sessões com pacientes simulados: {{link_playlist}}
>
> *Clínica-escola* · R$ 250 por mês, uns R$ 60 por sessão
> Toda a equipe da Clínica Allos também atende aqui, junto com os estagiários e os alunos da pós que passaram há pouco pelo processo seletivo. Por isso, eles ainda não acumularam avaliações suficientes pra entrar lá.
>
> Nas duas, você troca de terapeuta quando quiser. E, se não gostar, é só pedir que a gente devolve a primeira mensalidade.
>
> Pra começar, qual faz mais sentido pra você?

### `decisao.retomada_1`

**Quando:** 40 minutos depois da última mensagem da pessoa, se ela não respondeu à decisão, a qualquer hora.

> {{nome}}, ficou alguma dúvida sobre as duas clínicas? Se quiser, te explico com mais calma a diferença entre elas.

### `decisao.retomada_2`

**Quando:** 23 horas depois da última mensagem da pessoa; entre 22h e 6h, às 18h. É a última retomada.
**Botões:** [Clínica Allos] [Clínica-escola] [Opções fora da Allos]

> Oi, {{nome}}! Passando uma última vez por aqui. Procurar ajuda é a parte mais difícil, e essa você já fez. Agora é escolher onde. Se for na Allos e você não gostar, a gente devolve o valor do primeiro mês. Se preferir outro lugar, eu te ajudo a encontrar.

### `decisao.retomada_2_sem_frase`

**Quando:** no lugar de `decisao.retomada_2`, para quem já ouviu duas vezes que a Sofia ajuda mesmo fora da Allos.
**Botões:** [Clínica Allos] [Clínica-escola] [Opções fora da Allos]

> Oi, {{nome}}! Passando uma última vez por aqui. Procurar ajuda é a parte mais difícil, e essa você já fez. Agora é escolher onde. Se for na Allos e você não gostar, a gente devolve o valor do primeiro mês.

---

## 6. Retomada combinada

O mecanismo e os textos gerais da retomada combinada ([Me chama depois], o dia, o modelo `retomada_combinada` e o [Agora não]) são do núcleo (`nucleo/textos-fixos.md`), porque qualquer fluxo usa. Aqui fica só o que a terapia responde ao [Vamos retomar]; nas outras etapas, a retomada volta à pergunta pendente, de onde a pessoa parou.

### `decisao.vamos_retomar`

**Quando:** depois de [Vamos retomar], para quem parou na decisão ou nas objeções, antes do fechamento do pitch; quem parou depois dele volta a `valor.fechamento` (a revisar na implementação). [Me relembra] manda de novo `decisao.escolha`, com os valores que a pessoa viu. Para quem já tinha escolhido a clínica ou a faixa e só podia começar mais adiante, o [Vamos retomar] leva direto ao que viria depois da escolha: na clínica, a mensagem do pagamento; no R$ 200 e no R$ 150, a conferência da vaga.
**Botões:** [Clínica Allos] [Clínica-escola] [Me relembra]

> E aí, já se decidiu entre as duas clínicas?

---

## 7. Objeções (etapa 7)

### `objecoes.lembrete`

**Quando:** a pessoa parou de responder nas objeções. Um só, 23 horas depois da última mensagem dela; entre 22h e 6h, às 18h. Não sai se ela disse que não vai seguir, se marcou um dia para ser chamada ou se a conversa foi para a coordenadora; se ela parou depois do fechamento do pitch, vale o lembrete do caminho do valor.
**Botões:** [Clínica Allos] [Clínica-escola] [Opções fora da Allos]

> Oi, {{nome}}! Vamos escolher onde você vai começar sua terapia? Se for na Allos e você não gostar, a gente devolve o valor do primeiro mês. Se preferir outro lugar, eu te ajudo a encontrar.

Quando a terapia é para outra pessoa, a pergunta vira "Vamos escolher onde {{paciente}} vai começar a terapia?", nesta versão e na sem frase.

### `objecoes.lembrete_sem_frase`

**Quando:** no lugar de `objecoes.lembrete`, para quem já ouviu duas vezes que a Sofia ajuda mesmo fora da Allos.
**Botões:** [Clínica Allos] [Clínica-escola] [Opções fora da Allos]

> Oi, {{nome}}! Vamos escolher onde você vai começar sua terapia? Se for na Allos e você não gostar, a gente devolve o valor do primeiro mês.

### Indicações fora da Allos sem ser pelo preço (`indicar_fora`)

**Quando:** depois de a objeção ter sido respondida uma vez, se a pessoa mantém a condição: presencial fora do alcance da sede, ou usar o plano de saúde. As listas vêm da planilha "Clínicas-escola por capital (Sofia)" (aba Capitais, instituições por DDD; aba Pessoas de confiança, só presencial, só quem autorizou). No presencial, no máximo uma pessoa e uma instituição; com mais de uma pessoa no mesmo DDD, a Sofia alterna entre elas.

Regras dos textos do presencial:

- Quando a pessoa disse o lugar, ele vence o DDD: "olhando o seu DDD" vira "pra {{cidade}}" ("Mas, pra Recife, separei duas opções:"). Se ela corrigir depois da mensagem, a Sofia refaz a indicação com o lugar certo.
- A frase "Na Allos, o presencial é só na sede, em BH" sai quando a sede já apareceu na conversa; sem ela, o texto segue sem o "Mas" ("Entendi, presencial faz diferença pra você. Pra Recife, separei duas opções:").
- Depois do texto vêm os itens, no formato da coluna "Texto da Sofia" da planilha, e, para quem recebeu o aviso dos 60 dias, `faixas.ate_100_bolha_3`.

#### `fora.presencial_pessoa_e_instituicao`

> Entendi, presencial faz diferença pra você. Na Allos, o presencial é só na sede, em BH. Mas, olhando o seu DDD, separei duas opções: alguém que a gente conhece e em quem confia, e uma clínica-escola, que costuma ter fila porque é muito procurada.

#### `fora.presencial_pessoa`

> Entendi, presencial faz diferença pra você. Na Allos, o presencial é só na sede, em BH. Mas, olhando o seu DDD, posso te indicar alguém que a gente conhece e em quem confia:

#### `fora.presencial_instituicao`

> Entendi, presencial faz diferença pra você. Na Allos, o presencial é só na sede, em BH. Mas, olhando o seu DDD, separei um lugar. A gente dá prioridade ao rigor técnico também nas indicações, e lugares assim costumam ter fila, porque são muito procurados.

#### `fora.item_pessoa`

Formato do item de pessoa, vindo da coluna "Texto da Sofia" (exemplo):

> \*Nome\* · psicóloga, CRP 00/00000
> Atende presencialmente na Savassi, em BH. Pra combinar horário e valor: (contato)

#### `fora.presencial_nenhuma_1` e `fora.presencial_nenhuma_2`

**Quando:** não há nenhuma opção para o lugar; as duas bolhas juntas.

> Entendi, presencial faz diferença pra você. Na Allos, o presencial é só na sede, em BH. Achar terapia presencial de confiança em cada cidade do Brasil é um trabalho grande, e a gente vai montando essa lista aos poucos, com instituições e pessoas que conhece.

> Em algumas cidades eu já tenho indicação, mas, olhando o seu DDD, ainda não tenho uma que eu possa fazer com segurança. Vale procurar uma instituição mais tradicional, ou pedir indicação a alguém em quem você confia. E, se o online voltar a fazer sentido, é só me chamar aqui.

#### `fora.plano_de_saude`

> Entendi. A Allos não tem vínculo com plano de saúde. Pra usar o seu, a lista de psicólogos credenciados fica no aplicativo ou no site do plano. E vale saber: desde 2022, a ANS não deixa o plano limitar o número de sessões com psicólogo, desde que haja pedido médico.

---

## 8. Opções fora da Allos, caminho do valor e faixas (etapa 8)

### `fora.motivo`

**Quando:** depois de [Opções fora da Allos] (da decisão, da segunda retomada ou do lembrete das objeções), ou o mesmo pedido por escrito, sem o motivo. A resposta vai para o prompt das objeções.

> Claro. Meu trabalho é te ajudar a escolher a melhor opção pra você, mesmo que seja fora da Allos. Pra eu te indicar o lugar certo, preciso entender o motivo: o que te fez querer procurar fora?

### `fora.motivo_sem_frase`

**Quando:** no lugar de `fora.motivo` quando a mensagem anterior da Sofia acabou de dizer a mesma ideia (a segunda retomada e o lembrete das objeções dizem), ou quando a pessoa já a ouviu duas vezes.

> Claro. Pra eu te indicar o lugar certo, preciso entender o motivo: o que te fez querer procurar fora?

### `valor.fechamento`

**Quando:** fim do pitch do caminho do valor, para quem passou por [Opções fora da Allos] (já ouviu a ideia) ou já a ouviu duas vezes.
**Botões:** [Clínica-escola] [Quero outras opções]

> Se, pensando bem, a clínica-escola fizer sentido pra você, é só tocar nela. Se não, vou só te perguntar a faixa de preço que cabe no seu bolso, e te mostro as outras opções.

### `valor.fechamento_com_frase`

**Quando:** fim do pitch para quem chegou ao caminho do valor escrevendo (achou caro, disse que não cabe, pediu desconto), sem passar por [Opções fora da Allos], e ainda não ouviu a ideia duas vezes.
**Botões:** [Clínica-escola] [Quero outras opções]

> Meu trabalho é te ajudar a encontrar um lugar que dê pra pagar, mesmo que não seja na Allos. Se, pensando bem, a clínica-escola fizer sentido pra você, é só tocar nela. Se não, vou só te perguntar a faixa de preço que cabe no seu bolso, e te mostro as outras opções.

### `faixas.pergunta`

**Quando:** depois de [Quero outras opções]. A mensagem não diz o que é na Allos e o que é fora. Resposta escrita vai para o modelo, pelo prompt das faixas.
**Botões:** [R$ 200 por mês] [R$ 150 por mês] [Até R$ 100 por mês]

> Tudo bem. Qual dessas faixas cabe no seu bolso? Por sessão, dá uns R$ 50, R$ 35 ou até R$ 25.

### `faixas.ate_100_bolha_1`

**Quando:** depois de [Até R$ 100 por mês], e depois de [Opções fora da Allos] na mensagem da fila. Com três lugares. Com dois (sem clínica-escola na capital do DDD), a primeira frase vira "Separei dois lugares gratuitos."

> Separei três lugares que provavelmente cabem no seu bolso. Aqui na Allos, a gente sempre dá prioridade ao rigor técnico, inclusive quando indica outros lugares. Por isso, é bem provável que eles tenham fila: são lugares muito procurados.

### `faixas.ate_100_bolha_2`

**Quando:** junto com a bolha 1. Os dois itens nacionais e, quando houver, o regional, no formato da coluna "Texto da Sofia" da planilha. Quando a idade do paciente é conhecida, só os lugares que a atendem.

### `faixas.ate_100_bolha_3`

**Quando:** junto com as outras, só para quem recebeu o aviso dos 60 dias na ponte (`aviso_60_dias`). Vale também depois das indicações sem ser pelo preço.

> Pra conferir se essas indicações fizeram sentido pra você, daqui a uns dois meses eu te escrevo perguntando se conseguiu começar e como foi. O que você me contar ajuda a gente a escolher melhor os lugares que indica.

### `faixas.verificando`

**Quando:** logo depois de [R$ 200 por mês] ou [R$ 150 por mês].

> Me dá uns minutinhos pra eu ver se tem vaga nesse valor.

### `faixas.tem_vaga`

**Quando:** cinco minutos depois, com vaga. Em seguida, a mensagem do pagamento.

> Tem vaga, sim! Na clínica-escola, fica R$ {{faixa}} por mês pra você. Nessa faixa, às vezes forma fila, porque a procura é maior do que a gente consegue atender. No seu caso, você não vai precisar esperar.

### `faixas.sem_vaga`

**Quando:** cinco minutos depois, sem vaga. Com o interruptor da frase da fila desligado no painel (quando a espera cresce), sai sem ", mas ela costuma andar bem rápido": "...então forma fila. Você já entra nela..." (o interruptor: a revisar na implementação).
**Botões:** [Fico na fila] [R$ 250, sem fila] [Opções fora da Allos]

> Agora não tem vaga nesse valor. A procura por essa faixa é maior do que a gente consegue atender de uma vez, então forma fila, mas ela costuma andar bem rápido. Você já entra nela e só paga quando a sua vaga abrir. Aí eu te chamo aqui. Se preferir começar logo, no valor normal da clínica-escola, R$ 250 por mês, não tem fila.

### `faixas.fico_na_fila`

**Quando:** depois de [Fico na fila].

> Combinado. Quando a vaga abrir, eu te chamo aqui.

### `faixas.vaga_aberta`

**Quando:** quando os casos livres dos terapeutas da faixa cobrem a fila inteira, para todos da fila daquela faixa, entre 9h e 21h. **Modelo da Meta:** `vaga_aberta`.
**Botões:** [Quero começar] [Agora não dá] [Não preciso mais]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Abriram vagas de R$ {{faixa}} por mês na clínica-escola, e uma está reservada pra você até amanhã, às 21h. Depois disso, ela pode ir pra outra pessoa. Quer começar?

### `faixas.vaga_aberta_agora_nao`

**Quando:** depois de [Agora não dá].

> Tudo bem. Quando puder, é só me chamar aqui, que eu vejo se ainda tem vaga.

### `faixas.vaga_aberta_nao_preciso`

**Quando:** depois de [Não preciso mais].

> Tudo bem. Se precisar, é só me chamar aqui.

### Lembrete do caminho do valor

**Quando:** a pessoa some depois da pergunta do motivo, do fechamento do pitch ou da pergunta das faixas. Um só, 23 horas depois da última mensagem dela; entre 22h e 6h, às 18h. Repete a pergunta em que ela parou. Nenhuma versão diz que a Sofia ajuda mesmo fora da Allos, e não há [Agora não].

#### `valor.lembrete_motivo`

**Botões:** [O valor] [Outra coisa]

> Oi, {{nome}}! Pra eu te indicar o lugar certo, só falta saber o que pesou mais: o valor ou outra coisa?

#### `valor.lembrete_outra_coisa`

**Quando:** depois de [Outra coisa]. A resposta vai para o prompt das objeções.

> Claro. Me conta o que pesou, que eu te ajudo.

#### `valor.lembrete_fechamento`

**Botões:** [Clínica-escola] [Quero outras opções]

> Oi, {{nome}}! Na clínica-escola, a sessão sai uns R$ 60. E, se não gostar, a gente devolve o valor do primeiro mês. Quer começar por ela, ou te mostro as outras opções?

#### `valor.lembrete_faixas`

**Botões:** [R$ 200 por mês] [R$ 150 por mês] [Até R$ 100 por mês]

> Oi, {{nome}}! Ainda dá pra eu te ajudar a achar um valor que caiba no seu bolso. Falta só você me dizer qual dessas faixas dá pra você. Os valores são por mês, não por sessão.

---

## 9. Pagamento (etapa 9)

**Quando sai a mensagem do pagamento:** logo depois de qualquer escolha que leva ao pagamento: [Clínica-escola], [Clínica Allos], `faixas.tem_vaga`, [Quero começar] do `faixas.vaga_aberta` e [R$ 250, sem fila]. Quem disse que só pode começar mais adiante recebe a mensagem no dia combinado para chamá-la, pelo [Vamos retomar].

### `pagamento.valor`

Bolha 1.

> Pra começar, é só pagar a primeira mensalidade, de R$ {{valor}}. Assim que o pagamento cair, você escolhe o horário. E, se não gostar, a gente devolve.

### `pagamento.reserva_faixa`

**Quando:** nas faixas de R$ 200 e R$ 150, inclusive para quem vem do `faixas.vaga_aberta`, logo depois da primeira frase da bolha 1.

> A vaga nesse valor fica reservada pra você até {{amanhã | hoje}}, às 21h.

### `pagamento.forma`

Bolha 2. Se o Pix Automático não estiver liberado na conta da Allos, o botão e a explicação dele saem. Vale também, sozinha, na troca da forma de pagar do modo paciente, seguida do link da forma escolhida.
**Botões:** [Pix Automático] [Pix todo mês] [Cartão]

> Como prefere pagar? No Pix Automático, você autoriza uma vez – no app do banco – e os próximos meses saem sozinhos. Dá pra cancelar quando quiser, pelo próprio app.

### `pagamento.dados_pagador`

**Quando:** depois do toque na forma de pagar (decisão de 15/12). Só nome completo e CPF: o Asaas cria o cliente com eles, e a nota fiscal sai no nome e no CPF de quem paga, sem endereço. Telefone, e-mail, endereço e dados do cartão não são pedidos; a etapa dos dados não pede de novo. O nome que a pessoa já deu não é pedido de novo: o sistema escolhe a bolha pelo que já tem. Se quem paga é outra pessoa, a Sofia pede o nome completo e o CPF dela.

Bolha 1, quando já tem o nome completo de quem escreve:

> Pra eu gerar o seu pagamento, me passa o seu CPF?

Bolha 2, quando tem só o primeiro nome (a nota fiscal precisa do nome completo):

> Pra eu gerar o seu pagamento, me passa o seu sobrenome e o CPF?

Bolha 3, quando não tem o nome:

> Pra eu gerar o seu pagamento, me passa o nome completo e o CPF de quem vai pagar?

### `pagamento.link_pix_automatico`

**Quando:** depois de [Pix Automático].

> Aqui está o link: {{link}}. Na hora de pagar, o app do banco vai pedir pra você autorizar os próximos meses. O pagamento se confirma sozinho, sem você precisar mandar comprovante.

### `pagamento.link_pix_mes`

**Quando:** depois de [Pix todo mês].

> Aqui está o link: {{link}}. Nos próximos meses, eu te mando o Pix aqui, no dia do vencimento. O pagamento se confirma sozinho, sem você precisar mandar comprovante.

### `pagamento.link_cartao`

**Quando:** depois de [Cartão].

> Aqui está o link: {{link}}. Nos próximos meses, a cobrança cai sozinha no cartão.

### `pagamento.lembrete_forma`

**Quando:** a pessoa recebeu a mensagem do pagamento e parou antes de escolher como pagar. Um só, 23 horas depois da última mensagem dela; entre 22h e 6h, às 18h; nas faixas, no máximo às 18h do dia em que a reserva vence. Não fala da reserva.
**Botões:** [Pix Automático] [Pix todo mês] [Cartão]

> Oi, {{nome}}! Falta só você escolher como prefere pagar a primeira mensalidade, de R$ {{valor}}.

### `pagamento.lembrete_link`

**Quando:** como o anterior, para quem já recebeu o link.

> Oi, {{nome}}! O link da primeira mensalidade continua aqui: {{link}}. Assim que o pagamento cair, você já escolhe o horário.

### `pagamento.recebido` · a revisar na implementação

**Quando:** o pagamento cai com a janela de 24 h fechada, e a conversa ainda espera por ele: quem mandou comprovante e já seguiu para os dados, com o pagamento em conferência, não recebe. **Modelo da Meta:** `pagamento_recebido` (utilidade). Leva a primeira bolha do `dados.abertura`, que é onde a confirmação do pagamento é dita, uma vez só; depois do toque, ou de qualquer resposta, segue só o pedido dos dados.
**Botão:** [Vamos lá]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Recebi o seu pagamento. Agora só faltam uns dados, e aí a gente acha o seu horário.

---

## 10. Dados que faltam (etapa 10)

### `dados.abertura` · a revisar na implementação, com a primeira bolha aprovada

**Quando:** logo depois do pagamento. Duas bolhas: a frase aprovada e o pedido do que o Hamilton precisa e ainda não tem.

Bolha 1, aprovada:

> Recebi o seu pagamento. Agora só faltam uns dados, e aí a gente acha o seu horário.

"Recebi o seu pagamento." só sai quando o pagamento foi confirmado. Quando ele ainda está em conferência (a pessoa mandou comprovante e ele não apareceu no Asaas), a bolha começa em "Agora só faltam uns dados". Quando o `pagamento_recebido` já saiu, a bolha 1 não sai.

Bolha 2, o pedido: tudo o que falta numa pergunta só, na ordem da lista da equipe, que ainda vai ser fechada; o que a conversa já tem não é pedido de novo, e, se não falta nada, a bolha 2 não sai e o resumo vem em seguida. Nome e CPF de quem paga vêm do checkout do Asaas; quando outra pessoa pagou, o nome do checkout é o dela, e o nome completo de quem faz a terapia entra no pedido. Outra pessoa pagou quando o primeiro nome do checkout não é o de quem faz a terapia; sem checkout (pagamento em conferência), o nome completo também entra no pedido. Com o que se sabe hoje:

Para quem procura para si (a idade vem da identificação; esta só sai se faltar):

> Quantos anos você tem?

Para si, quando falta também o nome completo:

> Me passa o seu nome completo e a sua idade?

Para outra pessoa. {{paciente}} é o primeiro nome, se já foi dito, ou "quem vai fazer a terapia"; se a idade já foi dita, o pedido fica só com o nome.

> Me passa o nome completo e a idade de {{paciente}}?

### `dados.resumo` · a revisar na implementação

**Quando:** depois dos dados e, quando a terapia é para outro adulto, da escolha de quem o terapeuta chama. Só os dados operacionais, sem o motivo da procura e sem horário. Sai de novo depois de [Corrigir] e depois do `dados.lembrete`, quando ela parou nele.
**Botões:** [Tudo certo] [Corrigir]

Para quem procura para si:

> Pra confirmar: {{nome completo}}, {{idade}} anos. Está tudo certo?

Para outra pessoa, quando o terapeuta chama o paciente:

> Pra confirmar: a terapia é para {{nome completo}}, {{idade}} anos, e o terapeuta vai chamar {{primeiro nome}} no {{WhatsApp do paciente}}. Está tudo certo?

Para outra pessoa, quando o terapeuta fala primeiro com quem marcou (sempre, para menor de idade):

> Pra confirmar: a terapia é para {{nome completo}}, {{idade}} anos, e o terapeuta vai falar primeiro com você. Está tudo certo?

### `dados.quem_chama`

**Quando:** só quando a terapia é para outro adulto. Para menor de idade, o terapeuta chama o responsável, sem pergunta.
**Botões:** [Chamar {{paciente}}] [Falar comigo]. O botão leva só o primeiro nome; se passar de 20 caracteres, vira [Chamar direto].

> Pra se apresentar, o terapeuta pode chamar {{paciente}} direto ou falar primeiro com você. O que você prefere?

### `dados.whatsapp_paciente`

**Quando:** depois de [Chamar {{paciente}}]. A mensagem do horário sai na versão para outro adulto. Depois de [Falar comigo], sai a versão de sempre, e no aviso ao terapeuta {{quem chamar}} vira "{{nome}}, que fez a marcação".

> Qual é o WhatsApp de {{paciente}}?

### `dados.lembrete`

**Quando:** a pessoa pagou e parou nos dados. Um só, 23 horas depois da última mensagem dela; entre 22h e 6h, às 18h. Em seguida, o passo em que ela parou, de novo: o pedido dos dados ou o resumo, com [Tudo certo] [Corrigir].

> Oi, {{nome}}! Falta só conferir os seus dados pra gente achar o seu horário.

Para outra pessoa (a revisar na implementação):

> Oi, {{nome}}! Falta só conferir os dados de {{paciente}} pra gente achar o horário.

---

## 11. Horário (etapa 11)

### `horario.disponibilidade`

**Quando:** logo depois dos dados que faltam, e no começo de uma troca de terapeuta. Se a descoberta anotou uma condição de horário, o modelo parte dela ("Você comentou que à noite fica melhor. Quais dias da semana?"); se a resposta vier vaga, faz uma pergunta a mais, no máximo.

> Agora vamos achar o seu horário. Em que dias e períodos costuma ficar melhor pra você? Por exemplo: "terça ou quinta, à noite".

Para outra pessoa (a revisar na implementação):

> Agora vamos achar o horário de {{paciente}}. Em que dias e períodos costuma ficar melhor? Por exemplo: "terça ou quinta, à noite".

### `horario.lista`

**Quando:** depois da resposta de disponibilidade. Até 3 horários, só com dia e hora, sem o nome de quem atende; nunca duas opções no mesmo dia e horário. Para quem só pode começar mais adiante, a primeira data não vem antes da data de começo. Busca sem nenhum horário não manda a lista: o modelo diz que não achou nesses dias e pede outros (a revisar na implementação).
**Botões:** um por horário ([Quarta, 15h] [Quinta, 19h] [Sábado, 10h]); com menos horários, menos botões.

> Achei estes horários pra você:
> 1. Quarta, 15h, a partir de 16/12
> 2. Quinta, 19h, a partir de 17/12
> 3. Sábado, 10h, a partir de 19/12
>
> Se nenhum der, é só me falar, que eu busco outras opções.

### `horario.coordenadora`

**Quando:** depois de 3 rodadas de horário sem nada que sirva. Vira pendência da coordenadora no Hamilton.

> Vou chamar a coordenadora da clínica pra encontrar um horário pra você. Ela fala com você por aqui mesmo.

### `horario.reservado` · com mudança a revisar na implementação

**Quando:** depois que a pessoa escolhe o horário. Vale também quando o paciente é menor de idade, porque quem conversa é o responsável.

> Reservei com {{a Ana}} o horário de {{quarta-feira}}, às {{15h}}, que {{ela}} tem livre na agenda. Já passei o seu contato pra {{ela}}, e {{ela}} vai te chamar no WhatsApp, pelo número {{dela}}, pra se apresentar e confirmar com você. Se não der pra começar já {{nesta quarta, dia 16}}, vocês combinam a melhor data.

### `horario.reservado_outro_adulto` · com mudança a revisar na implementação

**Quando:** no lugar de `horario.reservado`, quando a terapia é para outro adulto e o terapeuta chama o paciente.

> Reservei com {{a Ana}} o horário de {{quarta-feira}}, às {{15h}}, que {{ela}} tem livre na agenda. Já passei pra {{ela}} o contato de {{paciente}}, e {{ela}} vai chamar {{paciente}} no WhatsApp, pelo número {{dela}}, pra se apresentar e confirmar o horário. Se não der pra começar já {{nesta quarta, dia 16}}, {{os dois}} combinam a melhor data.

### `horario.lembrete_disponibilidade`

**Quando:** a pessoa pagou e parou na pergunta de disponibilidade. Um só, 23 horas depois da última mensagem dela; entre 22h e 6h, às 18h.

> Oi, {{nome}}! Falta só achar o seu horário: em que dias e períodos costuma ficar melhor pra você?

Para outra pessoa (a revisar na implementação):

> Oi, {{nome}}! Falta só achar o horário de {{paciente}}: em que dias e períodos costuma ficar melhor?

### `horario.lembrete_lista`

**Quando:** a pessoa pagou e parou na lista. Como o anterior. Em seguida, a mesma lista, com os botões e o "Se nenhum der, é só me falar, que eu busco outras opções"; horário ocupado nesse meio-tempo sai.

> Oi, {{nome}}! Falta só escolher o horário:

---

## 12. Paciente novo: mensagens ao terapeuta e à equipe

### `equipe.paciente_novo`

**Quando:** junto com `horario.reservado`, para o terapeuta. **Modelo da Meta:** `paciente_novo`. {{quem chamar}} é o paciente ou, se for menor de idade, o responsável, como "{{nome}}, responsável por {{paciente}}", para o terapeuta saber quem é (a revisar na implementação). Não leva nada do que a pessoa contou na descoberta. O trecho "e já pagou a primeira mensalidade" só sai quando o pagamento foi confirmado; quando ele está em conferência, e na troca de terapeuta, a frase fica "{{Paciente}} vai começar terapia com você." (a versão sem o trecho também vai para aprovação da Meta, como `paciente_novo_sem_pagamento`).
**Botões:** [Vou chamar] [Não posso atender]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. {{Paciente}} vai começar terapia com você e já pagou a primeira mensalidade. Reservei o seu horário de {{quarta-feira}}, às {{15h}}, e a primeira sessão seria {{na quarta, dia 16}}. Chama {{quem chamar}} no WhatsApp, pelo {{telefone}}, pra se apresentar e confirmar. Se não der pra começar já nesse dia, vocês combinam a melhor data, e você atualiza no Hamilton.

### `equipe.vou_chamar`

**Quando:** depois de [Vou chamar].

> Combinado. Depois de combinar a primeira sessão com {{paciente}}, me conta aqui o dia que ficou, ou marca no Hamilton.

### `equipe.nao_posso_atender`

**Quando:** depois de [Não posso atender]. Vira chamado para a coordenadora.

> Tudo bem. Eu aviso a coordenadora agora, e ela resolve com você.

### `equipe.paciente_novo_sem_resposta`

**Quando:** o terapeuta não tocou no aviso em 24 horas; para a coordenadora e o supervisor, juntos. **Modelo da Meta:** `paciente_novo_sem_resposta`. {{Ontem}}: o código escreve "Ontem" quando o modelo sai 24 horas depois do aviso; se o envio passou para a manhã seguinte, pela janela das 9h às 21h, escreve o dia do aviso ("Na segunda-feira").
**Botão:** [Vou ver]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. {{Ontem}} avisei {{terapeuta}} de um paciente novo, {{paciente}}, com horário reservado {{para quarta, dia 16, às 15h}}, e {{ele}} ainda não respondeu. Você pode ver com {{ele}} se já chamou {{paciente}}?

### `equipe.vou_ver`

**Quando:** depois de [Vou ver].

> Combinado. Quando resolver, me avisa aqui ou marca a pendência como resolvida no Hamilton.

### Motivos da terapia no chamado para a coordenadora · a revisar na implementação

As frases que a terapia põe no chamado para a coordenadora (`coordenadora.chamado`, no núcleo), depois do nome da pessoa.

| Quando | {{motivo}} |
|---|---|
| Criança com menos de 11 anos (`menor_11`) | procura terapia para uma criança de {{idade}} anos |
| Paciente em risco, contado pela equipe (`risco`; sai a qualquer hora) | avisou que um paciente está em risco: {{resumo}} |
| Pedido de devolução (`devolucao`) | pediu a devolução da primeira mensalidade. O protocolo: estorno no Asaas, assinatura cancelada e o comprovante para a pessoa, com o convite para a ligação |
| Problema contado num contato de acompanhamento (`problema`; só avisa) | contou um problema no atendimento: {{resumo}} |
| Pagou e não terminou | pagou e parou antes de terminar a marcação |
| Terapeuta que não pode atender (`equipe.nao_posso_atender`) | precisa de outro terapeuta, porque o escolhido não pode atender |
| Troca de terapeuta (`iniciar_troca`) | vai trocar de terapeuta, e quem atendia precisa saber |
| Primeira sessão que não aconteceu e não tem data nova (`confirmar_sessao`, não resolvida) | tinha a primeira sessão marcada para {{data e hora}}, e ela não aconteceu nem tem data nova |
| Horário que não bate em três buscas (`horario.coordenadora`) | não achou horário em três buscas |

---

## 13. Depois da primeira sessão

### `pos_sessao.confirmacao`

**Quando:** duas horas depois do horário marcado, para o terapeuta; sem resposta em 24 horas, para o supervisor; sem resposta em três dias, para a coordenadora. Não sai se o Hamilton já registra que a sessão aconteceu. **Modelo da Meta:** `confirmacao_primeira_sessao`; com a janela aberta, vai direto. Para o próprio terapeuta, {{terapeuta}} é "você".
**Botões:** [Aconteceu] [Não aconteceu] [Foi remarcada]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Ainda não tenho a confirmação da primeira sessão de {{paciente}} com {{terapeuta}}, marcada para {{data e hora}}. Ela aconteceu?

### `pos_sessao.aconteceu`

**Quando:** depois de [Aconteceu]. O paciente recebe `pos_sessao.paciente`.

> Obrigada!

### `pos_sessao.nao_aconteceu`

**Quando:** depois de [Não aconteceu]. A resposta vai para o modelo do modo equipe.

> O que houve?

### `pos_sessao.remarcada`

**Quando:** depois de [Foi remarcada].

> Pra que dia e horário ficou?

### `pos_sessao.remarcada_data`

**Quando:** quando a resposta é a data.

> Obrigada! Confirmo de novo depois desse horário.

### `pos_sessao.paciente`

**Quando:** depois de "Aconteceu", ou do registro da sessão no Hamilton, uma vez só. **Modelo da Meta:** `pos_primeira_sessao`. Serve também para quem escreve por um menor de idade. Quando a terapia é para outro adulto, não sai (Alan, 14/12).
**Botões:** [Tudo certo] [Teve, sim]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Vi que a primeira sessão aconteceu e queria saber se eu e a equipe fizemos tudo certo até aqui. Teve algum problema comigo, com o pagamento, com a marcação ou com demora pra te responderem?

### `pos_sessao.o_que_aconteceu`

**Quando:** depois de [Teve, sim]. A resposta ao relato é do modelo.

> O que aconteceu?

### `pos_sessao.continuar`

**Quando:** para todo mundo, depois do passo anterior.
**Botões:** [Quero continuar] [Quero trocar]

> E sobre o atendimento com {{terapeuta}}: quer continuar ou prefere conhecer outra pessoa da equipe? Dá pra trocar a qualquer momento, agora ou mais pra frente.

### `pos_sessao.fechamento_google`

**Quando:** quer continuar e respondeu [Tudo certo].

> Que bom! Se puder, deixa uma avaliação da Allos no Google. Isso ajuda quem ainda está escolhendo onde fazer terapia: {{link_google}}
>
> E qualquer coisa, é só me chamar aqui.

### `pos_sessao.fechamento_problema`

**Quando:** quer continuar e relatou problema.

> Que bom! Qualquer coisa, é só me chamar aqui.

---

## 14. Aos 60 dias

### `sessenta.abertura`

**Quando:** no dia do contato, para os três grupos (em terapia na Allos; começou e saiu; não começou). **Modelo da Meta:** `sessenta_dias`. Sem botões: com mais de três, o WhatsApp mostra só os dois primeiros. A pessoa responde com o número.

> Oi, {{nome}}! Aqui é a Sofia, a assistente virtual da Allos. Faz dois meses que a gente conversou, e eu fiquei de voltar pra saber como você está. No geral, de 1 (muito mal) a 10 (muito bem), como você tem se sentido nessa última semana?

### `sessenta.lembrete`

**Quando:** 3 dias depois, para quem não respondeu, uma vez só. **Modelo da Meta:** `sessenta_dias_lembrete`.
**Botões:** [Topo ajudar] [Prefiro não]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Prometo que é a última vez que te escrevo sobre isso. Saber como você está ajuda a gente a melhorar o atendimento pra quem chega depois. São só algumas perguntas rápidas. Você topa ajudar?

### `sessenta.topo_ajudar`

**Quando:** depois de [Topo ajudar]. Com a lista de 1 a 10. Depois, as perguntas seguem a partir da segunda.

> Obrigada! No geral, de 1 (muito mal) a 10 (muito bem), como você tem se sentido nessa última semana?

### `sessenta.prefiro_nao`

**Quando:** depois de [Prefiro não]. Encerra.

> Tudo bem, obrigada mesmo assim. Se precisar de alguma coisa, é só me chamar aqui.

### `sessenta.nota_geral`

**Quando:** a pergunta 1, quando ela não foi na abertura nem no [Topo ajudar] (por exemplo, numa retomada combinada que para nela). Com a lista.

> No geral, de 1 (muito mal) a 10 (muito bem), como você tem se sentido nessa última semana?

### `sessenta.nota_problema`

**Quando:** se houve formulação na descoberta, depois da formulação no passado, escrita pelo modelo. Com a lista.

> De 1 (nada) a 10 (muito), quanto isso te afetou nessa última semana?

### `sessenta.continuou`

**Quando:** para quem começou na Allos e não está mais em terapia lá.
**Botões:** [Continuei] [Não continuei]

> Você continuou a terapia em outro lugar?

### `sessenta.comecou`

**Quando:** para quem não começou na Allos.
**Botões:** [Comecei] [Não comecei]

> Você chegou a começar terapia em algum lugar?

### `sessenta.indicacao`

**Quando:** depois de [Comecei], para quem recebeu indicações fora da Allos. Opções: os nomes das indicações que a pessoa recebeu (lugares ou pessoas) e [Outro lugar], em mensagem de lista, porque podem passar de três e de 20 caracteres; cada linha vai até 24 caracteres, com o nome curto de cada lugar, que vem de uma coluna nova da planilha (a revisar na implementação).

> Foi por uma das indicações que eu te fiz?

### `sessenta.mais_importante`

**Quando:** se houve formulação e a pessoa fez alguma terapia.
**Botões:** [Foi aquilo] [Outra coisa]

> Pensando na terapia: o mais importante que você trabalhou foi aquilo que te trouxe, ou outra coisa?

### `sessenta.o_que_foi`

**Quando:** depois de [Outra coisa]. O modelo formula e pede confirmação.

> O que foi?

### `sessenta.nota_nova`

**Quando:** depois da formulação nova confirmada. Com a lista.

> De 1 (nada) a 10 (muito), quanto isso te afetou nessa última semana?

### `sessenta.nota_antes`

**Quando:** logo depois de `sessenta.nota_nova`. Com a lista.

> E dois meses atrás, quando a gente conversou: de 1 (nada) a 10 (muito), quanto isso te afetava?

### `sessenta.motivo_saida`

**Quando:** só para quem começou na Allos e saiu, depois das notas. A resposta escrita é do modelo; o botão segue direto para o fechamento.
**Botão:** [Prefiro não dizer]

> Se puder, me escreve aqui o que fez você parar a terapia com a gente. Pode ser curtinho.

### Fechamentos

| Situação | Texto |
|---|---|
| Em terapia na Allos, melhorou, ainda sem pedido de avaliação | `sessenta.fechamento_avaliacao` |
| Em terapia na Allos, melhorou, já com pedido de avaliação | `sessenta.fechamento_indicacao` |
| Em terapia na Allos, não melhorou | `sessenta.fechamento_troca` |
| Saiu da Allos e não continuou | `sessenta.fechamento_voltar` |
| Saiu e continuou fora, ou não começou na Allos e começou fora | `sessenta.fechamento_agradecimento` |
| Não começou | `sessenta.fechamento_comecar` |

#### `sessenta.fechamento_avaliacao`

> Obrigada! Que bom saber que você está melhor.
>
> Uma última coisa: se puder, deixa uma avaliação da Allos no Google contando como foi a sua experiência. Isso ajuda quem ainda está escolhendo onde fazer terapia: {{link_google}}
>
> E qualquer coisa, é só me chamar aqui.

#### `sessenta.fechamento_indicacao`

> Obrigada! Que bom saber que você está melhor.
>
> Uma última coisa: se você conhece alguém pra quem terapia faria bem, conversa com essa pessoa. Se ela quiser, é só passar o nosso número. A gente nunca pede o contato de ninguém, pra respeitar a privacidade das pessoas.
>
> E qualquer coisa, é só me chamar aqui.

#### `sessenta.fechamento_troca`

> Obrigada! E lembra: qualquer coisa que você precisar, inclusive trocar de terapeuta, é só me chamar aqui. Falando direto comigo, as coisas andam mais rápido.

#### `sessenta.fechamento_voltar`

> Obrigada! Se quiser voltar pra terapia, me chama aqui que eu te ajudo a achar alguém, na Allos ou fora dela.

#### `sessenta.fechamento_voltar_sem_frase`

**Quando:** no lugar do anterior, para quem já ouviu duas vezes que a Sofia ajuda mesmo fora da Allos.

> Obrigada! Se quiser voltar pra terapia, me chama aqui que eu te ajudo a achar alguém.

#### `sessenta.fechamento_agradecimento`

> Obrigada! Que bom saber que você achou um lugar pra fazer terapia. Se precisar de alguma coisa, é só me chamar aqui.

#### `sessenta.fechamento_comecar`

> Obrigada! Se ainda fizer sentido começar, me chama aqui que eu te ajudo a achar alguém, na Allos ou fora dela.

#### `sessenta.fechamento_comecar_sem_frase`

**Quando:** no lugar do anterior, para quem já ouviu duas vezes.

> Obrigada! Se ainda fizer sentido começar, me chama aqui que eu te ajudo a achar alguém.

---

## 15. Mensalidades

### `mensalidade.pix_do_mes`

**Quando:** para quem paga o Pix mês a mês, no dia do vencimento, de manhã. **Modelo da Meta:** `pix_do_mes`. {{nome}} é o de quem tem o número na ficha, como no reconhecimento. É o ponto de partida: quem cuida do Asaas na equipe pode trocar por um jeito melhor que o Asaas ofereça, com as mesmas regras (uma mensagem por mês, nenhum aviso de atraso, nada com cara de cobrança de banco).
**Botão:** [Pagar com Pix]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. A mensalidade de {{mês}} vence hoje. É só pagar no Pix, pelo botão abaixo. O pagamento se confirma sozinho, sem você precisar mandar comprovante.

### `mensalidade.em_aberto`

**Quando:** 7 dias depois do vencimento sem pagamento, para o terapeuta, o supervisor e a coordenadora, ao mesmo tempo. **Modelo da Meta:** `mensalidade_em_aberto`. O mesmo texto vai para os três; {{terapeuta}} é "você" quando a mensagem vai para o próprio terapeuta.
**Botões:** [Tô ciente] [Já foi pago]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. A mensalidade de {{paciente}} venceu em {{data}} e ainda não foi paga. Quem conversa com {{primeiro nome}} sobre isso é {{terapeuta}}. Antes da conversa, vale conferir no Hamilton se o pagamento já caiu.

### `mensalidade.ja_foi_pago`

**Quando:** [Já foi pago], do terapeuta ou do supervisor. Vira pendência da coordenadora, que confere no Asaas e no banco.

> Obrigada, vou registrar. A coordenadora vai conferir.

### `mensalidade.ja_foi_pago_coordenadora`

**Quando:** [Já foi pago], da coordenadora.

> Obrigada, vou registrar.

### `mensalidade.to_ciente` · a revisar na implementação

**Quando:** depois de [Tô ciente]. Lembra os dois caminhos, como as outras respostas da equipe, e que o pagamento fecha a pendência sozinho.

> Combinado. Quando o pagamento cair, a pendência fecha sozinha. Se resolver de outro jeito, me avisa aqui ou marca como resolvida no Hamilton.

---

## 16. Modo paciente

Para quem já está em terapia (prompt em `prompts/paciente.md`). A troca de terapeuta usa os textos do horário, e a troca da forma de pagar, os do pagamento: a pergunta da forma e o link da forma escolhida.

### `paciente.devolucao` · a revisar na implementação

**Quando:** a pessoa pede a devolução da primeira mensalidade, em qualquer etapa depois do pagamento. A Sofia chama a coordenadora (`chamar_coordenadora`, motivo `devolucao`; a regra está no prompt da voz da terapia), e ela recebe o chamado com o protocolo.

> Vou chamar a coordenadora da clínica, que faz a devolução e te manda o comprovante por aqui mesmo.

### `paciente.segunda_via` · a revisar na implementação

**Quando:** a pessoa pede o link da mensalidade em aberto (`enviar_segunda_via`).

> Aqui está o link da mensalidade de {{mês}}: {{link}}. O pagamento se confirma sozinho, sem você precisar mandar comprovante.

### `paciente.valor` · a revisar na implementação

**Quando:** a pessoa pergunta quanto é a mensalidade ou quando vence (`enviar_valores`). Quando a terapia é de outra pessoa, "A sua mensalidade" vira "A mensalidade de {{paciente}}".

> A sua mensalidade é de R$ {{valor}} e vence todo dia {{dia}}.

---

## 17. Transição

### `transicao.migracao_asaas` · ponto de partida para a equipe (a transição dos pacientes atuais fica com ela)

**Quando:** para os pacientes atuais, uma vez, no vencimento seguinte à troca. {{nome}} é o de quem tem o número na ficha, como no reconhecimento. **Modelo da Meta:** `migracao_asaas`. Quem tem tudo pago por parceiro não recebe. Quem já paga no cartão por assinatura do Asaas só recebe se a assinatura precisar ser refeita, e aí a antiga é cancelada antes, para não haver cobrança dupla (**Conferir:** se a assinatura de hoje pode só ser ligada à ficha). As dúvidas vão para a coordenadora (prompt do modo paciente).
**Botão:** [Escolher como pagar], que abre o link da assinatura no Asaas.

> Oi, {{nome}}! Aqui é a Sofia, da Allos. A partir desta mensalidade, muda o jeito de pagar a terapia. Pelo botão abaixo, você escolhe como prefere pagar: Pix Automático, Pix todo mês ou cartão. O pagamento passa a se confirmar sozinho, sem precisar mandar comprovante.
>
> Qualquer dúvida, é só me escrever aqui, que a coordenadora da clínica responde.

---

## Marcadores

Os textos mostram os valores de hoje. O código troca cada um pelo marcador do painel.

| No texto | Marcador | Valor de hoje |
|---|---|---|
| R$ 500 (Clínica Allos, por mês) | `mensalidade_clinica_allos` | R$ 500 |
| uns R$ 120 (Clínica Allos, por sessão) | `sessao_clinica_allos` | R$ 120 |
| R$ 250 (clínica-escola, por mês) | `mensalidade_clinica_escola` | R$ 250 |
| uns R$ 60 (clínica-escola, por sessão) | `sessao_clinica_escola` | R$ 60 |
| R$ 200 e R$ 150 (faixas, por mês); {{faixa}} | preços das faixas | R$ 200 e R$ 150 |
| uns R$ 50, R$ 35 ou até R$ 25 (faixas, por sessão) | valor por sessão de cada faixa | R$ 50, R$ 35 e R$ 25 |
| Até R$ 100 | teto da faixa de indicações | R$ 100 |
| {{valor}} | valor da clínica ou da faixa que a pessoa escolheu | |
| {{link}} | link do checkout do Asaas da cobrança | |
| {{link_detalhes}} | página de detalhes dos dados | |
| {{link_playlist}} | playlist do YouTube com atendimentos simulados | |
| {{link_google}} | link do Google para deixar avaliação | |
| {{link_google_notas}} | página da Allos no Google, aberta nas avaliações (para ver as notas) | |
| "até amanhã, às 21h" e "às 21h" | fim da reserva: 21h do dia seguinte, que é o fim do horário de envio | 21h |

Os marcadores com exemplo entre as chaves ({{a Ana}}, {{quarta-feira}}, {{15h}}, {{nesta quarta, dia 16}}) mostram o formato: artigo e nome do terapeuta, dia da semana, hora, primeira data. {{ela}} e {{dela}} seguem o gênero do terapeuta, e {{os dois}}, o do terapeuta e o do paciente ("as duas" quando são duas mulheres). O gênero do terapeuta vem da tag do Hamilton; o do paciente, de `registrar_dados`, quando o nome ou o vínculo deixa claro; sem ele, fica "os dois" (a revisar na implementação).

{{paciente}}, antes de o nome aparecer, é como a identificação registrou quem vai ser atendido, com o possessivo ("Vamos escolher onde a sua filha vai começar a terapia?"); os textos com "de {{paciente}}" têm regra própria (`dados.abertura`) (a revisar na implementação).
