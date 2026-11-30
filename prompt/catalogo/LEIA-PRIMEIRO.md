# Esta pasta é rascunho

**A aplicação não lê nada daqui.** O que a Sofia diz ao paciente vem de `prompt/roteiro.txt`
e de `prompt/sofia-base-conhecimento.md`.

Estes blocos são o roteiro novo em construção, pensado para um motor de conversa que entrega
só o trecho que vale em cada momento. Esse motor ainda não foi adotado.

- Editar um arquivo daqui **não muda** o atendimento.
- Uma decisão que só está aqui **ainda não chegou** ao paciente. A lista do que falta levar
  para a produção está em `docs/DECISOES.md`, seção 2.
- O laboratório consegue rodar este rascunho no lugar do roteiro, para comparar:
  `py -3.14 laboratorio/rodar.py --pasta personas-reais --roteiro catalogo`.
