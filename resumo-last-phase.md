# Resumo da Etapa 3 — IA generativa (passos 3a, 3b e 3c)

Material de estudo sobre o que foi implementado no use case 3 (chat com tool calling e RAG sobre
um LLM local) e sobre os conceitos por trás. O plano completo está em [last-phase.md](last-phase.md).

## Visão geral

O admin ganhou uma aba **Chat**. O usuário pergunta em português e um LLM rodando localmente no
Docker (Ollama) responde de duas formas:

- **Dados vivos da frota** (quantos motoristas ativos, quem está parado, quem está perto de um
  ponto), por *tool calling*: o modelo pede uma função, o código executa e devolve o resultado.
- **Regras e políticas**, por *RAG*: o texto do Manual do Motorista é indexado como vetores no
  Postgres, e a busca por similaridade devolve os trechos que respondem à pergunta.

| Passo | Entrega |
|---|---|
| 3a | Ollama no Docker, cliente do LLM, configuração |
| 3b | Tools da frota, loop do agente, histórico no Redis, aba Chat |
| 3c | pgvector, manual indexado, busca vetorial, tool `search_manual`, avaliação |

## Os arquivos e o que cada um faz

### Infraestrutura (3a)

- **[ollama/Dockerfile](ollama/Dockerfile)**: imagem do servidor de LLM com versão fixa
  (`ollama/ollama:0.40.17`) e o certificado do proxy corporativo. O certificado precisa estar na
  imagem do *servidor*, porque é ele que baixa os modelos por HTTPS.
- **`ollama/certs/.gitkeep`**: mantém a pasta no git. O `.crt` fica fora, por regra no `.gitignore`.
- **[docker-compose.yml](docker-compose.yml)** (alterado): serviços `ollama` e `ollama-pull` (baixa
  os modelos uma vez e termina, no mesmo padrão do `migrate`), volume `ollama-data` e Postgres com
  a imagem `pgvector/pgvector`. As APIs **não** dependem do `ollama-pull`: o chat é opcional e não
  pode derrubar o mapa.

### Pacote `backend/app/ai/`

- **`__init__.py`**: vazio, só marca a pasta como pacote.
- **[llm.py](backend/app/ai/llm.py)**: cria o `client`, um `AsyncOpenAI` único apontado para o
  Ollama (timeout de 120 s, 1 retry). É usado pelo agente e pelo RAG.
- **[tools.py](backend/app/ai/tools.py)**: as tools que o modelo pode chamar.
  - Auxiliares: `_age_s`, `_duration` (segundos em texto, porque LLM erra aritmética),
    `_is_active` (mesmo critério do job de limpeza), `_active_drivers`, `_last_moves` (último
    deslocamento real, no Postgres) e `_describe` (formato compacto e uniforme).
  - Tools: `fleet_summary`, `drivers_in_city`, `find_nearby_drivers` (amplia o raio sozinha de
    2 para 5 e 15 km), `get_driver_status` e `search_manual`.
  - `TOOLS` (nome para função) é a lista de tools permitidas; `TOOL_SCHEMAS` é o que o modelo
    realmente vê; `run_tool` executa o pedido do modelo, descarta argumentos desconhecidos e
    transforma qualquer falha em `{"error": ...}`.
- **[agent.py](backend/app/ai/agent.py)**: o loop do agente.
  - `SYSTEM_PROMPT`, `LlmUnavailable` (erro de domínio que vira mensagem clara na tela).
  - `_history_key`, `_load_history`, `_save_turn`: histórico no Redis (`chat:{id}`, só pergunta e
    resposta final, últimas 10 mensagens, TTL de 1 h).
  - `_complete`: chamada ao modelo (`temperature=0.1`), traduzindo erros do SDK.
  - `_driver_ids`: coleta `driver_id` do resultado das tools.
  - `chat`: monta as mensagens, repete até 5 voltas (modelo, tools, modelo...) e devolve
    `{reply, tools, highlight_driver_id}`. O motorista a destacar no mapa é escolhido pelo código.
- **[rag.py](backend/app/ai/rag.py)**: indexação e busca do manual.
  - `_units`, `_pieces`, `chunk_manual`: cortam o manual em trechos de até 350 caracteres, sempre
    com o título da seção.
  - `_embed`: gera embeddings em lote.
  - `index_manual`: recria a tabela (`DELETE` + `INSERT` na mesma transação). É o job.
  - `search`: busca vetorial *small-to-big* (explicada abaixo).
- **[eval.py](backend/app/ai/eval.py)**: avaliação repetida do chat
  (`docker compose exec api_1 python -m app.ai.eval`). Cada pergunta roda N vezes, com conversa
  nova a cada rodada. Resultado atual: 12/21.

### Dados (3c)

- **[knowledge/manual-motorista.md](backend/app/knowledge/manual-motorista.md)**: manual com
  regras fictícias, seções `##`. Fica em `backend/` porque o container só enxerga essa pasta.
- **[alembic/versions/0002_manual_chunks.py](backend/alembic/versions/0002_manual_chunks.py)**:
  ativa a extensão `vector` e cria `manual_chunks` com `vector(768)`, sem índice.

### Frontend (3b)

- **[admin/js/chat.js](backend/app/static/admin/js/chat.js)**: painel do chat. Guarda o id da
  conversa no `sessionStorage`, mostra "pensando…", bloqueia o input durante a espera e renderiza
  a resposta com `textContent`. Não conhece o mapa: recebe um callback para quando a resposta cita
  um motorista.

### Arquivos alterados

- **[rpc.py](backend/app/rpc.py)**: `@op(..., background=True)`, `is_background()`, a op
  `chat.send` e `jobs.run` em background.
- **[ws_handler.py](backend/app/ws_handler.py)**: ops em background rodam em `asyncio.Task`.
- **[jobs.py](backend/app/jobs.py)**: registra o job `index_manual`.
- **[models.py](backend/app/models.py)**: modelo `ManualChunk`.
- **[settings.py](backend/app/settings.py)**: `llm_base_url`, `llm_model`, `embed_model`.
- **JS do admin**: `rpc.js` (timeout por chamada), `api.js` (`sendChat`, 130 s), `map.js`
  (`focusDriver`), `main.js` (`showTrail` e ligação do chat), `index.html` e `styles.css`.

## Como os arquivos se conectam

Pergunta no chat:

```
chat.js → api.sendChat → rpc.js → WebSocket /ws
 → ws_handler._handle (is_background → create_task)
 → rpc.call → chat_send → agent.chat
     ├─ Redis: histórico da conversa
     ├─ llm.client → Ollama (qwen2.5:3b)
     └─ tools.run_tool
          ├─ store → Redis (posições atuais)
          ├─ _last_moves → Postgres (positions)
          └─ search_manual → rag.search
               ├─ llm.client → Ollama (embedding da pergunta)
               └─ Postgres (manual_chunks)
 → resposta → chat.js → onDriverMentioned → map.focusDriver + showTrail
```

Indexação do manual:

```
painel Jobs → jobs.run (background) → jobs.run_job → JOBS["index_manual"]
 → rag.index_manual → manual-motorista.md → chunk_manual → _embed
 → manual_chunks (tabela criada pela migration 0002)
```

Direção das dependências, sem ciclos: `rpc` depende de `agent`, que depende de `tools`, que
depende de `rag`, que depende de `llm`. O `jobs` também depende de `rag`, mas o `rag` não conhece o
`jobs`. A camada de baixo (`llm`, `store`, `db`) nunca conhece a de cima, então trocar o provedor
de LLM mexe só em `llm.py`.

## Conceitos

### 1. Busca vetorial

**Embedding.** Um modelo lê um texto e devolve um vetor, aqui com 768 números. Textos de sentido
parecido geram vetores parecidos: "posso cancelar sem multa?" fica perto de "o passageiro cancela
sem custo até 2 minutos" e longe de "qual a capital da França?".

**Distância de cosseno.** Mede o ângulo entre dois vetores, não o tamanho deles. `0` significa
mesmo sentido, `1` sem relação e `2` sentidos opostos.

**pgvector.** Adiciona ao Postgres o tipo `vector(768)` e o operador `<=>` (distância de cosseno).
A busca é SQL comum:

```sql
SELECT section, content
FROM manual_chunks
ORDER BY embedding <=> :vetor_da_pergunta
LIMIT 5;
```

**Sem índice.** Sem índice, o Postgres compara a pergunta com cada linha (são 21) e ordena. O
resultado é exato e leva microssegundos. Índices como HNSW só compensam com milhares de linhas, e
são aproximados: trocam um pouco de precisão por velocidade. Por isso a migration não cria índice.

**Limite importante.** A busca acha o trecho mais *parecido*, não o *relevante*: ela sempre devolve
algo, mesmo para uma pergunta fora do assunto. Nos testes, perguntas relevantes ficaram entre 0,35
e 0,57 de distância e as fora do assunto a partir de 0,41. As faixas se sobrepõem, então um corte
por distância não funcionou e foi abandonado.

### 2. Como funciona o `rag.search`

1. `_embed` transforma a pergunta em vetor, chamando o Ollama.
2. Uma query SQL traz os 5 chunks mais próximos, ordenados por distância.
3. `best.setdefault(section, d)` agrupa por seção. Como a lista já vem ordenada, guarda a menor
   distância de cada seção.
4. Fica com até 3 seções (`max_sections`). Isso limita o tamanho do prompt, que divide a janela de
   4096 tokens com o histórico e os schemas das tools.
5. Uma segunda query busca todos os chunks dessas seções, ordenados por `id`, que é a ordem do
   texto no manual.
6. Junta os chunks de cada seção e retorna `[{section, content, distance}]`.

Exemplo real: a pergunta "o que acontece se o motorista ficar 10 minutos sem sinal?" teve como
melhor chunk "Em túneis ou áreas sem cobertura..." (distância 0,352), da seção "Sinal, GPS e
inatividade". O resultado foi a seção inteira (809 caracteres) mais a seção "Cancelamento" (949).

Depois, `tools.search_manual` embrulha o resultado em `{instrucao, trechos}` e entrega ao modelo.
Se a tabela estiver vazia, devolve um erro pedindo para rodar o job `index_manual`.

### 3. Busca small-to-big

**O conflito de tamanho.** Chunk pequeno gera um embedding preciso (um assunto só), mas tem pouco
contexto. Chunk grande tem contexto, mas o embedding mistura assuntos e a busca fica diluída. Além
disso, o modelo de embedding usado lê apenas 128 tokens e descarta o resto em silêncio.

**A solução.** Comparar em pedaços pequenos e entregar ao LLM um pedaço grande. O nome técnico é
*parent document retrieval*.

**O bug que motivou a técnica.** O chunk "quedas de sinal menores que 5 minutos não têm nenhuma
consequência" chegava sozinho ao modelo. A regra "após 5 minutos sem sinal o motorista é removido
do mapa" estava em outro chunk. O modelo concluiu que 10 minutos sem sinal não tinha consequência.
Com a seção inteira, as duas regras chegam juntas.

**Neste projeto.** O "grande" é a seção `##`. Não existe tabela separada: a seção é reconstruída
juntando os chunks que têm o mesmo `section`.

**Custo.** Mais tokens no prompt e mais ruído. Num modelo de 3B parâmetros com janela de 4096
tokens isso pesa, e é por isso que o limite é de 3 seções.

### 4. Como funciona o `asyncio.Task`

**Base.** O asyncio roda uma única thread com um *event loop*. Uma função `async def` pode ser
pausada, e cada `await` é um ponto de pausa em que o loop aproveita para executar outra coisa. É
concorrência cooperativa, não paralelismo.

**`await` contra `create_task`.**

- `await f()` executa e espera o resultado. O código seguinte só roda depois.
- `asyncio.create_task(f())` agenda a corrotina no loop e devolve um objeto `Task` imediatamente.
  Quem chamou segue em frente.

**O problema no projeto.** O `serve` lê as mensagens de um socket uma por vez. Com `await` num
`chat.send` que leva de 5 a 60 segundos, o socket ficaria parado esperando o LLM (*head-of-line
blocking*). Com `create_task`, o loop volta a ler a próxima mensagem; a task espera o Ollama (I/O)
e o loop atende o resto. No teste, o analytics respondeu em 0,1 s enquanto o chat levava 4,2 s.

**O código em [ws_handler.py](backend/app/ws_handler.py).**

```python
task = asyncio.create_task(_request(ws, r, conn.role, msg))
background.add(task)
task.add_done_callback(background.discard)
...
finally:                          # socket fechou
    for task in background:
        task.cancel()
```

**Armadilhas tratadas.**

1. *Referência fraca.* O loop guarda só uma referência fraca às tasks. Sem uma referência forte,
   o garbage collector pode destruir a task no meio da execução. O `set background` é essa
   referência, e o `add_done_callback(discard)` o mantém limpo.
2. *Cancelamento.* `task.cancel()` injeta `CancelledError` no próximo `await` da task. Ele herda
   de `BaseException`, então o `except Exception` do `_request` não o captura e a task termina
   limpa. Se o socket fechou, ninguém vai ler a resposta.
3. *Exceção sem dono.* Um erro numa task que ninguém aguarda só aparece como aviso no final. Por
   isso `_request` captura tudo e responde com erro, e o envio dessa resposta também fica num
   `try`, porque o socket pode já ter fechado.
4. *Só ajuda em I/O.* Código que bloqueia a thread (`time.sleep`, cálculo pesado, cliente HTTP
   síncrono) trava o loop inteiro, inclusive as outras tasks. Por isso o cliente do LLM é
   `AsyncOpenAI`.

**Efeito colateral aceito.** As respostas do chat podem chegar fora de ordem em relação às outras
ops. Não quebra nada: o `rpc.js` casa cada resposta pelo `id`. As ops normais continuam em ordem,
o que garante que o `join` termine antes dos pedidos seguintes.

## Fio condutor da etapa

- **Estado fora do processo:** histórico do chat no Redis, manual no Postgres, como na Fase 2.
- **Falha localizada:** o que é opcional (o LLM) não derruba o que é essencial (o mapa).
- **Medir antes de decidir:** modelo de embedding, tamanho de chunk, corte por distância e
  `tool_choice` mudaram por causa de medição, não de suposição.
- **Regra determinística no código, linguagem no modelo:** duração em texto, filtro de inativos,
  ampliação do raio e escolha do motorista destacado ficam no código.
- **Saída do LLM é entrada não confiável:** renderizada com `textContent`, e só as tools da
  lista permitida executam.

---

# Resumo da Etapa 4b — Relatório diário com Temporal

Material de estudo do passo 4b. Decisões detalhadas em [last-phase.md](last-phase.md) (seção 4b).

## Visão geral

Um relatório em PDF (motoristas por cidade + clima do dia) é gerado por um **workflow** do
Temporal. Dois gatilhos iniciam o mesmo workflow: a **Schedule** `daily-report` (00:00 em
`REPORT_TZ`, todas as cidades, dia = ontem) e um pedido avulso (hoje pelo `cli.py`; no 4c pelo
admin). O worker grava o PDF em `backend/reports-out/` e o envia por e-mail (Gmail SMTP).

```
Schedule 00:00 ─┐                     ┌─▶ fetch_drivers   (Postgres, km via LAG)
cli / admin ────┴─▶ CityReportWorkflow├─▶ fetch_weather × N cidades, em paralelo (serviço weather)
                    (servidor Temporal├─▶ render_pdf      (fpdf2 → arquivo, devolve o caminho)
                     guarda o histórico└─▶ send_email      (smtplib + STARTTLS)
```

## Os arquivos e o que cada um faz

| Arquivo | Papel | Conceito |
|---|---|---|
| `reports/data.py` | Tipos que viajam entre workflow e activities (`ReportInput`, `DriverRow`, `Report`...) | Tudo vira JSON no histórico: só tipos simples e dados pequenos |
| `reports/activities.py` | Trabalho com efeito colateral: banco, HTTP, disco, e-mail, conta de fuso | Activity = unidade de retry; idempotência; `non_retryable` |
| `reports/pdf.py` | Monta o PDF (função pura) | Separar lógica pura de I/O facilita testar |
| `reports/workflows.py` | A receita: ordem dos passos, retries, degradação | Determinismo, `workflow.now()`, sandbox |
| `reports/worker.py` | Processo que puxa tarefas da fila e cria a Schedule | Task queue, Schedule idempotente |
| `reports/cli.py` | Cliente: inicia o workflow e espera o resultado | Cliente ≠ worker; workflow ID previsível |
| `reports/test_reports.py` | 12 testes: puros, SQL com rollback, workflow com activities falsas | Fila de teste isolada |
| `docker-compose.yml` | `temporal` (dev server, UI em 127.0.0.1:8233) e `report-worker` | O worker não depende do `weather`: o retry cobre |

## Conceitos

### 1. Workflow, activity, worker, servidor
- **Servidor Temporal:** guarda o histórico de cada execução e as filas. Não executa código seu.
- **Worker:** processo seu que *puxa* tarefas da fila (`reports`) e executa workflows e activities.
  Pode cair e voltar: a tarefa espera na fila.
- **Workflow:** decide *o que* fazer e em que ordem. Não toca no mundo externo.
- **Activity:** faz o trabalho de verdade. Se falhar, o Temporal repete segundo a `RetryPolicy`.

### 2. Determinismo e replay
Se o worker cai, o workflow é reexecutado do começo; activities já concluídas devolvem o
resultado gravado. Por isso o workflow não pode usar `datetime.now()`, rede ou disco: a hora vem de
`workflow.now()`, a mesma em toda reexecução. O SDK roda o workflow num **sandbox** que barra parte
desses erros. Lição prática: `zoneinfo` não funciona lá dentro, então a conta "ontem no fuso"
virou a activity local `yesterday`.

**Falha de workflow ≠ falha de activity:** erro numa activity segue a `RetryPolicy` (com limite).
Erro no código do workflow faz o Temporal repetir a *tarefa* indefinidamente, esperando um
deploy que conserte o código. Foi o que travou os testes.

### 3. Retry: quem decide o quê
- A **activity** classifica o erro: exceção comum = temporário (repete);
  `ApplicationError(non_retryable=True)` = definitivo (para já).
- O **workflow** define a política: espera inicial, multiplicador (backoff), espera máxima, prazo
  total (`schedule_to_close_timeout`).
- Clima: 404/422 não repetem; 502, 504, rede e códigos inesperados repetem por até 10 min.
  Se mesmo assim falhar, o relatório sai com "clima indisponível" (**degradação graciosa**).

### 4. Idempotência e at-least-once
- `fetch_drivers` só lê: repetir é seguro.
- `render_pdf` sobrescreve o mesmo arquivo: repetir é seguro.
- `send_email` **não** é idempotente: se o Gmail aceitar e a conexão cair antes da confirmação, o
  retry manda de novo. É entrega *pelo menos uma vez*; para relatório, duplicar é melhor que perder.

### 5. Claim check
O que uma activity devolve fica no histórico (limite de 2 MB por valor). O PDF fica no disco e só
o caminho passa adiante. Com vários workers em máquinas diferentes, o arquivo iria para um storage
compartilhado (S3).

### 6. Agregação no banco (funções de janela)
Um dia tem ~220 mil posições. `LAG(...) OVER (PARTITION BY driver_id ORDER BY recorded_at)` dá a
posição anterior do mesmo motorista; o Postgres calcula a distância de cada trecho e devolve uma
linha por motorista. Dois bugs que só apareceram com dados reais:
- `LEAST(1, NULL)` vale `1` no Postgres (ignora NULL): a 1ª posição virava 20.015 km.
- Um teto de 50 m/s apagava quase todo trecho, porque o simulador anda a ~58 m/s. A regra virou
  "lacuna maior que `stale_after_s` não conta".

### 7. Schedules
`cron 0 0 * * *` com `time_zone_name=REPORT_TZ`; `overlap=SKIP` (não empilha execuções);
`catchup_window=1 dia` (se o servidor estava fora à meia-noite, roda ao voltar). O worker cria ou
atualiza a Schedule a cada boot (idempotente). Diferente de APScheduler dentro da API, que com 4
réplicas dispararia 4 vezes.

## Fio condutor
A API, o worker e o serviço de clima podem cair a qualquer momento; o Temporal transforma
"tentar de novo até dar certo, sem duplicar o que já foi feito" em configuração, não em código.

---

# Resumo da Etapa 4c — Disparo pelo admin

Decisões detalhadas em [last-phase.md](last-phase.md) (seção 4c).

- **Fluxo:** botão "Gerar" → `reports.run` (valida e **inicia** o workflow, responde com o `workflow_id`) →
  `reports.status` a cada 2 s (estado, activities pendentes com a tentativa, resultado) → link para a Temporal UI.
- **Conceitos:** requisição assíncrona (inicia agora, consulta depois); cliente Temporal e conexão preguiçosa;
  idempotência por `workflow_id` determinístico; `WorkflowIDConflictPolicy` (`FAIL`, `USE_EXISTING`,
  `TERMINATE_EXISTING`); isolamento de falhas (Temporal fora do ar não derruba o mapa); visibilidade (listar execuções por consulta);
  XSS (`textContent` em vez de `innerHTML`).
- **Id do relatório:** `report-sao_paulo-2026-11-23`; com destinatário, `-` + hash curto do e-mail.

