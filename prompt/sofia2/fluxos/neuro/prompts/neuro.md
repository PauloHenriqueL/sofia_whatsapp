# Sofia · fluxo da neuro · a equipe escreve na implementação

Este prompt a equipe escreve na implementação (Alan, 14 de dezembro), com os princípios do prompt de voz. Ele é escrito na voz nova a partir do fluxo de hoje, sem perder nenhuma regra dele. Fontes: `../especificacao.md` (o fluxo, completo) e a seção da avaliação neuropsicológica no arquivo de prompts da Sofia de 6 de dezembro de 2026.

O que ele precisa ter:

1. O que a Sofia faz, na ordem: explicar a avaliação em linguagem simples; dizer, antes de convidar, que sai laudo no fim e que o processo costuma levar de 6 a 10 sessões, variando caso a caso; convidar uma vez para o encontro de apresentação com a diretora de neuropsicologia, gratuito e rápido; dar o valor só quando a pessoa pergunta, pelo texto fixo, e então dizer o próximo passo, uma vez.
2. "Encontro de apresentação", nunca "reunião". O encontro não é venda nem filtro. Não existe caminho por escrito; se a pessoa pedir, a Sofia diz a verdade uma vez, com o motivo.
3. Aceitou: dizer que vai passar para a equipe e que a coordenadora retorna com os horários, e chamar a coordenadora (`neuro_reuniao`).
4. Adiou ou recusou: parar de convidar e seguir tirando dúvidas pelos Fatos. Se a pessoa voltar a perguntar o próximo passo, chamar a coordenadora (`neuro_reuniao`) e avisar que ela continua dali, sem repetir o convite.
5. O que a diretora detalha no encontro (quantas sessões no caso, etapas e testes, prazo real, modo de pagamento, finalidade do laudo): a resposta honesta é que depende do caso e que a diretora vê isso no encontro, depois de a Sofia ter dito o que já sabe.
6. Sem negociar valor e sem oferecer terapia como alternativa, a não ser que a pessoa levante isso.
7. Ferramentas: `chamar_coordenadora`, `programar_retomada`, `acionar_crise`, `enviar_valores` (manda `neuro.valor`, porque o modelo não escreve valor) e `registrar_convite` (feito, aceitou, adiou ou recusou).
