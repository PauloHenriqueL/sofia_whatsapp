# Sofia · parceiros · textos fixos

O formato é o mesmo dos textos da terapia (ver `fluxos/terapia/textos-fixos.md`, "Como ler cada texto"). Os textos das etapas que o fluxo usa da terapia são os da terapia, com as versões descritas na especificação de parceiros. Nenhum texto deste fluxo fala de outra clínica, de faixa ou de lugar fora da Allos. Os que vêm no lugar de um texto da terapia dizem qual substituem; o texto da terapia não muda.

### `parceiros.vinculo` · a escrever

**Quando:** o parceiro foi reconhecido, antes de qualquer outra coisa.
**Botões:** sim e não, com as palavras da ficha do parceiro.

Precisa ter: a pergunta simples e direta sobre o vínculo, como a ficha do parceiro pede (na prefeitura, se a pessoa trabalha na prefeitura de lá), sem presumir o gênero de quem escreve.

### `parceiros.sem_vinculo` · a escrever

**Quando:** a pessoa diz que não tem o vínculo. Em seguida, a conversa segue na venda da terapia.

Precisa ter: com naturalidade, que o benefício é para quem tem o vínculo (na prefeitura, os funcionários, e não quem mora na cidade nem familiares), e que ela pode fazer terapia na Allos do jeito de sempre. Sem constrangimento e sem insistir no assunto do parceiro.

### `parceiros.beneficio` · a escrever

**Quando:** o vínculo foi confirmado. Um texto base, completado com o que a ficha de cada parceiro diz.

Precisa ter: que o atendimento é pelo parceiro; como funciona (online por chamada de vídeo, sessões semanais de 50 minutos em dia e horário fixos, troca de terapeuta sem custo se a pessoa não se sentir bem); e o próximo passo. Quando o parceiro paga tudo, nenhum valor: só que é pago pelo parceiro e não custa nada para a pessoa. Quando a pessoa paga uma parte, o valor da parte dela por mês. Pode dizer, numa frase, o que é a Allos.

### `parceiros.valor` · a escrever

**Quando:** a pessoa pergunta quanto paga (`enviar_valores`), em qualquer etapa, no lugar de `preco.valores` e da mensagem de preço da terapia.

Precisa ter: quando o parceiro paga tudo, que não custa nada para ela, sem valor nenhum; quando ela paga uma parte, o valor da parte dela, por mês, pela ficha do parceiro, e nenhum outro valor.

### `parceiros.aviso` · a escrever

**Quando:** logo depois do `aviso.ia`, no lugar do `aviso.escolha` da terapia.
**Botões:** [Pode perguntar]

Precisa ter: que a conversa inicial faz parte do atendimento pelo parceiro; a mesma promessa do `aviso.escolha` sobre o que a pessoa contar (serve para escolher quem vai atender); e, com clareza, que nenhum dado sensível ou individual vai para o parceiro: ele recebe só números gerais, sem nome, e nunca sabe quem faz terapia. Sem [Só pelo horário]. O toque em [Pode perguntar] fica registrado como na terapia. Vem logo depois do benefício e do `aviso.ia`: são três bolhas seguidas, então cada uma curta.

### `parceiros.paciente_novo` · a escrever

**Quando:** no lugar do `equipe.paciente_novo` da terapia, junto com `horario.reservado`, para o terapeuta. **Modelo da Meta:** `paciente_novo_parceiro`.
**Botões:** [Vou chamar] [Não posso atender]

Precisa ter: o texto do `equipe.paciente_novo`, sem "e já pagou a primeira mensalidade", e, logo depois da primeira frase, que {{paciente}} vem pelo convênio com {{parceiro}} e quem paga. Quando o parceiro paga tudo, que não há pagamento a combinar com a pessoa; quando ela paga uma parte, que mensalidade em aberto, nesse caso, fica com a coordenadora.

### `parceiros.pos_sessao`

**Quando:** no lugar do `pos_sessao.paciente` da terapia, quando o parceiro paga tudo. É o texto aprovado sem "com o pagamento", porque a pessoa não pagou nada. **Modelo da Meta:** `pos_primeira_sessao_parceiro`.
**Botões:** [Tudo certo] [Teve, sim]

> Oi, {{nome}}! Aqui é a Sofia, da Allos. Vi que a primeira sessão aconteceu e queria saber se eu e a equipe fizemos tudo certo até aqui. Teve algum problema comigo, com a marcação ou com demora pra te responderem?

### `parceiros.nps` · a escrever

**Quando:** no contato depois da primeira sessão, depois da resposta à primeira pergunta (e, se a pessoa relatou problema, da resposta do modelo ao relato), antes do `pos_sessao.continuar`. Com a lista de 1 a 10.

Precisa ter: a pergunta de recomendação do NPS (de 1 a 10, o quanto a pessoa recomendaria a Allos a alguém que procura terapia), com o que querem dizer o 1 e o 10. A escala é de 1 a 10, e não de 0 a 10, porque a lista do WhatsApp tem no máximo 10 opções; no cálculo, 9 e 10 são promotores e de 1 a 6, detratores, e quem daria 0 dá 1, que conta igual.

