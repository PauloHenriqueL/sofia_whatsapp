# CLAUDE.md

Sofia é o bot de WhatsApp da Allos: recebe quem procura terapia, explica, cadastra no
Hamilton (o sistema clínico, em `../hamilton-api`) e passa para a coordenação o que não é
dela. Está **em produção**, atendendo paciente de verdade.

Todo o projeto é em **português brasileiro**: código, comentários, commits e documentação.

> Este arquivo foi reescrito em **30/11/2026**. O anterior tinha 112 KB, com status de agosto
> no topo, e quem o lia tomava decisão antiga por atual. Ele está em
> `docs/historico/CLAUDE-ate-2026-11-30.md` e **não é referência**.

---

## 🔴 O que vale hoje (leia antes de mexer em qualquer texto da Sofia)

**1. O roteiro em produção é `prompt/roteiro.txt`.** É o arquivo que a Sofia lê em toda
conversa. Até 30/11/2026 ele se chamava `prompt/sofia_v01.txt`; é o mesmo arquivo, só o nome
mudou, porque "v01" fazia parecer versão antiga. Não existe versão mais nova rodando.

**2. `prompt/catalogo/` é rascunho. A aplicação não lê essa pasta.** É o roteiro novo em
construção, escrito para um motor que ainda não foi adotado. Editar um arquivo de lá **não
muda nada** no que a Sofia diz. Uma decisão só chega ao paciente quando está em
`prompt/roteiro.txt` (ou na base de conhecimento, ou no código).

**3. As decisões em vigor estão em [`docs/DECISOES.md`](docs/DECISOES.md).** Cada linha diz
se a decisão já está em produção ou se ainda falta aplicar. Quando o roteiro de produção
contradiz uma decisão de lá, **é o roteiro que está atrasado**: a correção é levar a decisão
para o roteiro, nunca "voltar" a decisão para o que o roteiro diz.

**4. `docs/historico/` não é referência.** São documentos de ciclos encerrados (agosto de
2026 em diante). Servem para entender por que algo é como é. Não tire deles regra, valor,
status nem próximo passo.

**5. Valores não moram em arquivo.** Preço da terapia, piso, Clínica Allos, avaliação
neuropsicológica, parcelas, prazos e interruptores (cobrança, pesquisa, áudio, modo teste)
são os do painel, em `/painel/config`. O que está em `.env.example` ou em documento é só o
valor inicial. O modelo da OpenAI em uso é o do painel do Render (`OPENAI_MODEL`).

**6. Em dúvida sobre o que o código faz, leia o código.** As seções de status da
documentação já envelheceram mais de uma vez.

### Os textos que a Sofia usa

| Arquivo | O que é | Vai para o modelo? |
|---|---|---|
| `prompt/roteiro.txt` | Roteiro do atendimento: fluxo, tom, regras | Sim, em toda conversa |
| `prompt/sofia-base-conhecimento.md` | Fatos sobre a Allos, anexados ao roteiro | Sim |
| `prompt/revisao.txt` | Regras do revisor, que confere a fala antes de sair | Sim, na revisão |
| `prompt/pesquisa-*.md`, `pesquisa-*.txt` | Pesquisas (entrada, 1ª sessão, reencaminhamento, encerramento) | Sim, no modo pesquisa |
| `prompt/cobranca.md` | Como falar da mensalidade | Sim, no modo cobrança |
| `prompt/terapeuta.md` | Conversa com terapeuta da equipe: pedido de férias; outro assunto vai para a coordenação | Sim, em conversa de terapeuta |
| `prompt/contrato-terapeutico-allos.md` | Contrato | Não |
| `prompt/catalogo/*.md` | **Rascunho** do roteiro novo | **Não** |

O código que liga cada texto ao seu uso é `app/services/config_prompt.py`. Não há mais edição
de texto pelo painel: mudar texto é editar o arquivo e publicar.

**Pedaços do roteiro que o código lê e que não podem sumir sem mexer no código junto:**
- `{{PRECO_TERAPIA}}`, `{{PRECO_CLINICA_ALLOS}}`, `{{DATA_HOJE}}`, `{{LISTA_CAPTACOES}}` e
  parecidos: preenchidos por `llm_client.carregar_system_prompt`.
- `[[CONFIRMAR_DADOS]]`: é o que faz sair os botões "Tudo certo" / "Corrigir".
- As expressões "R$", "nome completo" e "tudo certo assim": `app/services/etapa.py` lê as
  falas da Sofia por elas para mostrar no painel onde cada pessoa parou. Há teste que quebra
  se o roteiro perder essas expressões.
- Nenhum arquivo de `prompt/` pode conter o nome de alguém da equipe (há teste). No roteiro a
  coordenadora é "nossa coordenadora clínica".

---

## Como trabalhar neste repositório

- **`main` é produção.** Todo push na `main` faz o Render publicar sozinho, em uns 5 minutos.
- **Victor** commita direto na `main`. **Qualquer outra pessoa** (e o Claude dela) trabalha
  em branch e abre pull request para o Victor aprovar.
- **Hamilton (`../hamilton-api`) nunca recebe commit na `main`.** Lá é sempre branch: o
  deploy de lá roda migração sozinho e o sistema é usado por terapeutas e coordenação.
- **Mudança de roteiro: uma por vez, e medida.** O laboratório (`laboratorio/`) conversa com
  a Sofia usando pacientes simulados. As skills `simular-pacientes` e `melhorar-prompt`
  descrevem o procedimento. Mudar o roteiro olhando uma conversa só foi como ele chegou a
  650 linhas.
- **Toda proposta de mudança no roteiro diz o que remove.** Só acrescentar regra faz o modelo
  obedecer à letra e perder o sentido.
- **Testar em produção manda alerta de verdade.** Escalada e cadastro disparam WhatsApp para
  a coordenação e criam ficha no Hamilton. Para testar pelo próprio celular, o número entra
  em "Modo teste" em `/painel/config`; casos que escalam vão para o laboratório.

### Comandos

```bash
py -3.14 -m pytest tests -q            # suíte inteira (uns 2 minutos)
py -3.14 -m pytest tests/test_etapa.py # um arquivo
py -3.14 -m ruff check app             # lint
uvicorn app.main:app --reload          # rodar local (http://localhost:8000)
alembic upgrade head                   # banco

# laboratório (usa a chave da OpenAI do .env; não fala com WhatsApp nem com o Hamilton)
py -3.14 laboratorio/rodar.py --pasta personas-reais
py -3.14 laboratorio/rodar.py --pasta personas-aleatorias --turnos-max 10
```

- **Precisa de `.env` até para rodar teste**: `app/config.py` cria as configurações no
  import. Os valores podem ser falsos; use `DATABASE_URL=sqlite:///sofia_dev.db`.
- **A suíte não fala com a internet.** `tests/conftest.py` trava o transporte de rede, porque
  um teste já criou links de pagamento na conta real do Stripe. Cada teste sobe o próprio
  SQLite em memória e simula OpenAI, WhatsApp e Hamilton.
- O `.env` local tem credenciais **reais** do WhatsApp. Rodar a aplicação local sem as travas
  do runbook (`.claude/skills/testar-conversa`) manda mensagem para paciente de verdade.

---

## Mapa do código

```
[WhatsApp] ⇄ Meta Cloud API ⇄ FastAPI no Render ⇄ Postgres (Neon)
                                   ├─ OpenAI (conversa, revisão, leituras)
                                   ├─ Hamilton (cadastro, pesquisas, encaminhamento)
                                   ├─ Stripe (links de pagamento)
                                   └─ Painel da equipe (Jinja + HTMX, /painel)
```

A regra de negócio fica em `app/services/`, nunca nos routers.

| Onde | O que faz |
|---|---|
| `routers/webhook.py` | Recebe a mensagem e conduz o turno: chama o modelo, executa as ferramentas, revisa e envia |
| `routers/tasks.py` | Tarefas do cron externo (`/tasks/...`, protegidas por `TASKS_TOKEN`) |
| `routers/painel.py` | Telas da equipe: Hoje, Conversas, Terapeutas, Acompanhamento, Pagamentos, Resultados, Configurações |
| `services/llm_client.py` | Chamada à OpenAI e montagem do roteiro com os valores do painel |
| `services/tools.py` | Ferramentas que o modelo pode acionar (cadastrar, passar para a coordenadora, valor menor, chamar de volta) |
| `services/revisao.py` | Confere a fala antes de sair (ação que não aconteceu, negativa falsa, nome errado, repetição, tamanho) |
| `services/saida.py` | Última barreira: tira da fala o que nunca pode chegar ao paciente |
| `services/escalation.py` | Passar a conversa para a equipe, dados antes de passar, alertas |
| `services/cadastro.py`, `hamilton_client.py` | Cadastro no Hamilton (procura antes de criar) |
| `services/reconhecimento.py` | Reconhece pelo telefone quem já tem ficha no Hamilton e confirma com a pessoa |
| `services/anotacao.py` | Guarda no painel o que a pessoa já contou, antes do cadastro |
| `services/etapa.py` | Onde cada pessoa parou (lista de conversas e Resultados) |
| `services/hoje.py` | A fila do que precisa de uma pessoa da equipe |
| `services/contato.py` | Conversa de paciente ou de terapeuta; modo teste |
| `services/programadas.py` | Mensagem marcada para uma data ("te chamo em fevereiro") |
| `services/seguimento.py`, `cadastro_abandonado.py` | Quem parou de responder |
| `services/pesquisa.py` | Pesquisas de entrada, 1ª sessão, reencaminhamento e encerramento |
| `services/cobranca.py`, `pagamentos.py`, `stripe_client.py`, `links.py` | Mensalidade, links de pagamento e link curto |
| `services/encaminhamento.py`, `lembretes_terapeutas.py` | Escolha de terapeuta e avisos aos terapeutas |
| `services/config_negocio.py` | Valores editáveis no painel |
| `services/serializacao.py` | Uma conversa por vez e espera de alguns segundos para juntar mensagens seguidas |

O detalhe de cada parte, com o que já quebrou e a regra que ficou, está em
[`docs/referencia/arquitetura.md`](docs/referencia/arquitetura.md). **Leia a seção do módulo
antes de mexer nele.**

---

## Armadilhas que já custaram caro

Cada uma tem a história em `docs/referencia/arquitetura.md`.

- **Nunca registrar em log o conteúdo de mensagem** nem nome de paciente. É dado de saúde
  (LGPD). Telefone em log passa por `utils.mascarar_telefone`.
- **`paciente_hamilton_id` preenchido é o que a cobrança automática procura.** Qualquer
  código novo que ligue uma conversa a uma ficha precisa decidir o que acontece com a
  cobrança (ver `reconhecimento.py`).
- **`conversa.atualizada_em` tem atualização automática**, e a lista de conversas ordena por
  ela. Tarefa de fundo que grava na conversa usa `UPDATE` explícito, senão embaralha a lista.
- **O cron externo corta o pedido em 30 segundos** e desliga a tarefa depois de falhas
  seguidas. O que roda dentro de `/tasks/...` tem teto de itens e de tempo por rodada.
- **O modelo esquece de acionar ferramenta.** Regra que não pode falhar vai para o código
  (dados antes de passar a conversa, leitura da confirmação de paciente, anotação).
- **Varredura nova que fale com paciente precisa filtrar `eh_terapeuta`.** Não há trava
  central.
- **Stripe: `cancel_at` não existe na criação do link.** Quem encerra o parcelado é
  `/tasks/stripe`. Teste com simulação não pega contrato de API quebrado.
- **No Hamilton, a variável `SOFIA_API_DATABASE_URL`**, se estiver no serviço de produção,
  manda paciente real para o banco de teste.
- **A Sofia não diz o nome de ninguém da equipe ao paciente.** Há trava no código para o
  nome da coordenadora, e teste que varre `prompt/`.

---

## Onde está o resto

| Documento | Para quê |
|---|---|
| [`docs/DECISOES.md`](docs/DECISOES.md) | Decisões em vigor sobre como a Sofia fala e vende, com o que falta aplicar |
| [`docs/referencia/arquitetura.md`](docs/referencia/arquitetura.md) | Como cada parte funciona e por quê |
| [`docs/referencia/workflow.md`](docs/referencia/workflow.md) | O dia a dia: paciente, Sofia, coordenação e Hamilton |
| [`docs/referencia/DEPLOY.md`](docs/referencia/DEPLOY.md) | Render, variáveis e cron |
| [`docs/demandas/`](docs/demandas/) | Demandas com especificação ainda útil (avaliação, contrato, app instalável, terapeutas, pendências do Stripe) |
| [`laboratorio/README.md`](laboratorio/README.md) | Pacientes simulados |
| [`docs/historico/`](docs/historico/) | Ciclos encerrados. **Não é referência.** |
