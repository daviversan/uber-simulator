# Uber Simulator — Última fase: Use Cases 3 (IA generativa) e 4 (relatório automatizado)

## Contexto

Última etapa do projeto de aprendizado. O PLANO.md já esboça a Fase 4 (chat com tool calling via
OpenAI) e a Fase 5 (relatório com APScheduler + lock no Redis). Os requisitos novos mudam as duas:

- **UC3:** modelo **local** no Docker (Ollama, sem OpenAI) + chat que combina **tool calling**
  (dados vivos da frota) com **RAG** sobre um "Manual do Motorista" (conhecimento estático).
- **UC4:** relatório gerado **on demand (botão no admin) E automaticamente à meia-noite todos os
  dias**, orquestrado pelo **Temporal**. PDF enviado por **Gmail SMTP**, com clima vindo de um
  **serviço novo** (`weather`) que encapsula a OpenWeather One Call API 4.0. Motoristas
  identificados por `driver_id`.

Decisões tomadas: Tool calling + RAG; só Ollama; Gmail SMTP real; só `driver_id`.

Princípio mantido: cada passo roda sozinho e ensina um conceito. Ordem: 3a → 3b → 3c → 4a → 4b → 4c → 4d.
Cada passo tem um bloco **📚 Estude** com os conceitos e fontes — leia antes de codar.

---

## Arquitetura final

```
nginx ─▶ api_1..4 ──┬─▶ redis    (estado, pub/sub, histórico do chat, cache do clima)
                    ├─▶ postgres (positions + manual_chunks com pgvector)
                    ├─▶ ollama   (LLM qwen2.5:3b + embeddings nomic-embed-text)    [UC3]
                    └─▶ temporal (botão "Gerar relatório" inicia workflow)          [UC4]
temporal (Schedule 00:00) ─┐
                           ▼
                     report-worker (mesma imagem do backend) ─┬─▶ postgres
                                                              ├─▶ weather ─▶ OpenWeather API
                                                              └─▶ smtp.gmail.com
Temporal UI: localhost:8233
```

Serviços novos: `ollama`, `ollama-pull` (one-shot), `temporal`, `report-worker`, `weather`.

---

## Use Case 3 — Copiloto do admin: tool calling + RAG com Ollama

### 3a — Ollama no Docker
- Serviço `ollama` (build de `ollama/Dockerfile`: `FROM ollama/ollama` + certs do proxy
  corporativo, igual ao [backend/Dockerfile](backend/Dockerfile) — sem isso o pull falha com erro
  de TLS no Zscaler), volume `ollama-data`, healthcheck `ollama list`.
- Serviço one-shot `ollama-pull` (mesmo padrão do `migrate`): baixa `qwen2.5:3b` e
  `nomic-embed-text`. **As APIs NÃO dependem dele** (decisão revista na implementação): o chat
  é opcional e o mapa não pode ficar fora do ar esperando ~2 GB de download nem cair se o pull
  falhar — isolamento de falhas / *graceful degradation*. O chat trata "modelo indisponível".
- Porta 11434 **não** publicada no host (Ollama não tem autenticação); `OLLAMA_KEEP_ALIVE=30m`
  (troca RAM por latência); imagem fixada em `ollama/ollama:0.40.17`; `LLM_MODEL`/`EMBED_MODEL`
  no `.env`, lidos pelo `ollama-pull` e pela API.
- `backend/app/ai/llm.py`: `AsyncOpenAI` compartilhado (async para não travar o event loop;
  timeout 120 s, 1 retry).
- Settings novos em [backend/app/settings.py](backend/app/settings.py): `llm_base_url`
  (`http://ollama:11434/v1`), `llm_model`, `embed_model`.
- Cliente: SDK `openai` apontado para o endpoint compatível do Ollama (padrão de mercado).
- README: Docker no Mac roda em CPU (sem Metal), ~5–15 tokens/s; reservar ≥8 GB de RAM.

📚 **Estude**
- O que é um LLM local, quantização e por que 3B parâmetros cabe num notebook —
  [Ollama README](https://github.com/ollama/ollama) · [Ollama no Docker Hub](https://hub.docker.com/r/ollama/ollama)
- API compatível com OpenAI (mesmo cliente, outro servidor) —
  [Ollama OpenAI compatibility](https://github.com/ollama/ollama/blob/main/docs/openai.md)
- Ordem de inicialização e serviços one-shot no Compose —
  [Docker: Control startup order](https://docs.docker.com/compose/how-tos/startup-order/)
- Tokens, contexto e temperatura — [OpenAI: Text generation](https://platform.openai.com/docs/guides/text-generation)

### 3b — Tool calling (`backend/app/ai/`) — ✅ feito
- `tools.py` — 4 tools (não 5: menos opções = menos erro num modelo 3B): `fleet_summary`,
  `drivers_in_city(city_id enum)`, `find_nearby_drivers(lat, lon, radius_km)`,
  `get_driver_status(driver_id)`. Reusam `store.py`; "parado" vem do Postgres (último
  deslocamento em `positions`), porque o heartbeat renova o timestamp no Redis sem mover.
  Só o que está em `TOOLS` executa; erros voltam ao modelo como `{"error": ...}`.
- `agent.py` — loop à mão (máx. 5 voltas), `temperature=0.1`, histórico compacto no Redis
  (`chat:{id}`, só pergunta/resposta final, últimas 10, TTL 1 h). O motorista a destacar no mapa
  é decidido em código (ids vindos de tools que aparecem na resposta), não pelo modelo.
- `@op("chat.send", background=True)`: ops lentas rodam numa task à parte no `ws_handler.py`,
  sem travar as outras mensagens do socket; tasks guardadas num set e canceladas ao desconectar.
- `rpc.js` com timeout por chamada (chat: 130 s; resto: 10 s).
- Aba "Chat" (`admin/js/chat.js`): `textContent` (resposta do LLM é não confiável), id da
  conversa no `sessionStorage`, tools usadas e tempo exibidos sob cada resposta.

**Lições que vieram dos testes** (cada uma virou código, não prompt):
- LLM erra aritmética: recebeu 960902 s e disse "16 minutos" → a tool entrega "11 dias" pronto.
- Motoristas fantasmas de sessões antigas contavam como ativos → filtro por `stale_after_s`.
- O 3B dizia "vou tentar com raio maior" sem chamar a tool → a tool amplia o raio sozinha.
- O modelo respondia do histórico sem consultar → prompt exige tool a cada pergunta.
- Limite aceito: coordenadas de lugares vêm da "memória" do modelo ("Paulista" virou Praça da
  Sé). A correção real seria uma tool de geocodificação.

📚 **Estude**
- Tool/function calling: o modelo não executa nada, ele *pede* — você executa —
  [OpenAI: Function calling](https://platform.openai.com/docs/guides/function-calling) ·
  [Ollama: Tool support](https://ollama.com/blog/tool-support)
- O loop do agente e quando NÃO precisa de agente —
  [Anthropic: Building effective agents](https://www.anthropic.com/research/building-effective-agents)
- JSON Schema (como descrever parâmetros) — [Understanding JSON Schema](https://json-schema.org/understanding-json-schema/)
- System prompt e boas práticas — [OpenAI: Prompt engineering](https://platform.openai.com/docs/guides/prompt-engineering)
- Por que o histórico não pode ficar na memória do processo — revisar a Fase 2 do PLANO.md +
  [The Twelve-Factor App: Processes](https://12factor.net/processes)

### 3c — RAG do Manual do Motorista
- `docs/manual/manual-motorista.md`: 2–3 páginas de regras fictícias (tarifas por cidade,
  cancelamento, acidente, heartbeat/inatividade, aeroportos), seções `##`.
- Postgres → imagem `pgvector/pgvector:pg16` (exige `docker compose down -v` uma vez —
  documentar). Migration `0002_manual_chunks.py`: `CREATE EXTENSION vector` + tabela
  `manual_chunks(id, section, content, embedding vector(768))`; model em
  [models.py](backend/app/models.py); dependência `pgvector`.
- `ai/rag.py`:
  - `index_manual()` — corta por seção/parágrafo, gera embeddings no Ollama, `DELETE` + `INSERT`.
    Registrado como job `index_manual` em `JOBS` de [jobs.py](backend/app/jobs.py) → aparece no
    painel Jobs com "Run now" (reuso total, inclusive `job_runs`).
  - `search_manual(query, k=3)` — embedding da pergunta + `ORDER BY embedding <=> :q LIMIT 3`.
- Tool nova `buscar_no_manual(pergunta)`; system prompt: "para regras, use buscar_no_manual e
  cite a seção; nunca invente regra".

📚 **Estude**
- O que é RAG e por que reduz alucinação —
  [Pinecone: Retrieval-Augmented Generation](https://www.pinecone.io/learn/retrieval-augmented-generation/)
- Embeddings e similaridade de cosseno —
  [OpenAI: Embeddings](https://platform.openai.com/docs/guides/embeddings) ·
  [Ollama: Embedding models](https://ollama.com/blog/embedding-models)
- Chunking (como cortar o texto muda o resultado) —
  [Anthropic: Contextual retrieval](https://www.anthropic.com/news/contextual-retrieval)
- Busca vetorial no Postgres —
  [pgvector](https://github.com/pgvector/pgvector) · [pgvector-python](https://github.com/pgvector/pgvector-python)
- Migrations em tabela nova/extensão — [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html)

**Perguntas de teste:** "quantos motoristas ativos em São Paulo?", "quem está mais perto da
Paulista?", "o driver_03 está parado?", "posso cancelar uma corrida em Londres sem multa?",
"o que acontece se eu ficar 10 minutos sem sinal?" (usa as duas fontes).

---

## Use Case 4 — Relatório diário com Temporal

### Dois gatilhos, um workflow
O mesmo `CityReportWorkflow` é iniciado por dois caminhos — a lógica existe uma vez só:

| Gatilho | Quem dispara | Cidades | Data |
|---|---|---|---|
| **On demand** | botão "Gerar" na aba Relatórios do admin → op `reports.run` → `client.start_workflow` | a escolhida | a escolhida (default: hoje) |
| **Meia-noite, todo dia** | **Temporal Schedule** `daily-report`, cron `0 0 * * *` em `REPORT_TZ` | todas | ontem (o dia que acabou de fechar) |

Por que Temporal e não APScheduler dentro da API: com 4 APIs o APScheduler dispararia 4 vezes. O
Schedule mora no servidor Temporal — dispara **uma** vez, e se o worker estiver fora do ar, a
execução espera e roda quando ele voltar.

### 4a — Serviço `weather` (container próprio, pasta `weather/`)
- FastAPI mínimo; Dockerfile com o mesmo bloco de certs do backend.
- `GET /weather?city=London&date=2026-11-15`:
  1. Geocoding API (`/geo/1.0/direct?q=...&limit=1`) → lat/lon
  2. One Call 4.0 `/data/4.0/onecall/timeline/1day?lat&lon&start=<unix 00:00 UTC>&units=metric&lang=pt_br`
  3. JSON enxuto: `{city, date, temp_min, temp_max, description, precipitation_mm, wind_ms}`
- `GET /health`; erros 404 (cidade não encontrada) e 502 (falha da OpenWeather).
- Cache no Redis `weather:{city}:{date}` (dia passado não muda; poupa a cota de 1.000/dia).
- `.env`: `OPENWEATHER_API_KEY` (assinatura "One Call API", 1.000 chamadas/dia grátis).
- Só na rede interna do compose (porta exposta apenas em dev para testar com curl).

📚 **Estude**
- Por que um serviço separado (responsabilidade única, isolar a chave e a cota) —
  [Martin Fowler: Microservices](https://martinfowler.com/articles/microservices.html)
- A API usada — [One Call API 4.0](https://openweathermap.org/api/one-call-4?collection=one_call_api) ·
  [Geocoding API](https://openweathermap.org/api/geocoding-api)
- Cliente HTTP assíncrono e timeouts — [HTTPX: Async](https://www.python-httpx.org/async/)
- Cache-aside com TTL — [Microsoft: Cache-Aside pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside)
- Unix timestamp e UTC — [Python: datetime](https://docs.python.org/3/library/datetime.html)

### 4b — Temporal + worker
- Serviço `temporal`: imagem `temporalio/temporal`, comando
  `server start-dev --ip 0.0.0.0 --db-filename /data/temporal.db` (um container, SQLite, UI em
  `localhost:8233`, volume `temporal-data`). Simples de propósito; produção seria cluster +
  Postgres — anotar.
- Serviço `report-worker`: `build: ./backend`, `command: python -m app.reports.worker` (mesmo
  truque do `migrate`: reusa `db.py`, `models.py`, `cities.py`, `settings.py`, `geo.py`).
- `backend/app/reports/`:
  - `activities.py`
    - `fetch_city_drivers(city_id, date)` — agrupa `positions` por `driver_id` no dia (avg
      lat/lon, nº de pontos, primeiro/último sinal, km via `geo.haversine_m` entre pontos
      consecutivos) e classifica com `nearest_city` (técnica de `analytics.by_city`).
    - `fetch_weather(city_name, date)` — `httpx` → `http://weather:8000/weather`.
    - `render_pdf(data) -> bytes` — `fpdf2`: cabeçalho, bloco de clima, tabela de motoristas
      (driver_id, pontos, km, primeiro/último sinal), total por cidade.
    - `send_email(pdf, subject)` — `smtplib` + `EmailMessage.add_attachment`, Gmail
      `smtp.gmail.com:587` com STARTTLS e app password.
  - `workflows.py` — `CityReportWorkflow(cities, date | None, email_to | None)`: sem data →
    "ontem" via `workflow.now()` (workflow é determinístico: nada de `datetime.now()`);
    activities com `RetryPolicy` e timeouts; um PDF com uma seção por cidade.
  - `worker.py` — conecta, registra workflow/activities e cria de forma idempotente a Schedule
    `daily-report` (cron `0 0 * * *`, fuso `REPORT_TZ`, default `America/Sao_Paulo`, todas as cidades).
- O "dia" do relatório é o dia em `REPORT_TZ`, convertido para UTC no SQL.
- `.env`: `SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, REPORT_EMAIL_TO, REPORT_TZ, TEMPORAL_ADDRESS`.
- requirements: `temporalio`, `fpdf2`, `httpx`.

📚 **Estude**
- Orquestração durável: workflow vs activity vs worker —
  [Temporal: Get started with Python](https://learn.temporal.io/getting_started/python/) ·
  [Curso Temporal 101 (Python)](https://learn.temporal.io/courses/temporal_101/python/)
- Determinismo (por que `workflow.now()`) — [Temporal: Workflows](https://docs.temporal.io/workflows)
- Retries, timeouts e idempotência — [Temporal: Activities](https://docs.temporal.io/activities) ·
  [Temporal: Retry policies](https://docs.temporal.io/encyclopedia/retry-policies)
- Agendamento — [Temporal: Schedules](https://docs.temporal.io/schedules) · [crontab.guru](https://crontab.guru/)
- SDK e exemplos — [temporalio/sdk-python](https://github.com/temporalio/sdk-python) ·
  [samples-python](https://github.com/temporalio/samples-python)
- Dev server — [Temporal CLI: server start-dev](https://docs.temporal.io/cli/server#start-dev)
- Fusos horários — [Python: zoneinfo](https://docs.python.org/3/library/zoneinfo.html)
- PDF — [fpdf2: tutorial](https://py-pdf.github.io/fpdf2/Tutorial.html)
- Email com anexo — [Python: email examples](https://docs.python.org/3/library/email.examples.html) ·
  [smtplib](https://docs.python.org/3/library/smtplib.html) ·
  [Google: senhas de app](https://support.google.com/accounts/answer/185833)

### 4c — Disparo on demand pelo admin
- Ops novas em [rpc.py](backend/app/rpc.py): `reports.run` (`{city_id, date?, email?}` →
  `client.start_workflow(...)` → `workflow_id`) e `reports.status` (`handle.describe()`).
- Cliente Temporal criado no `lifespan` de [main.py](backend/app/main.py).
- Admin: aba "Relatórios" com select de cidade (`cities.list`), data, botão "Gerar", status e
  link para a execução na Temporal UI; mostra também a próxima execução da Schedule.

📚 **Estude**
- Iniciar e consultar workflows de fora do worker (client) —
  [Temporal Python: Temporal Client](https://docs.temporal.io/develop/python/temporal-client)
- Workflow ID e evitar duplicata (ex.: `report-sao_paulo-2026-11-15`) —
  [Temporal: Workflow ID](https://docs.temporal.io/workflow-execution/workflowid-runid)

### 4d — Extra opcional (ponte com o UC3)
- Activity `summarize` chamando o Ollama com os números **agregados** para um parágrafo de resumo
  executivo no topo do PDF. Lição: agregue antes, o LLM interpreta — não jogue linhas cruas no prompt.

📚 **Estude** — [OpenAI: Prompt engineering](https://platform.openai.com/docs/guides/prompt-engineering)
(seção sobre fornecer dados de referência)

---

## Documentação
- `last-phase.md` (este documento) na raiz.
- Atualizar Fases 4 e 5 do [PLANO.md](PLANO.md) apontando para `last-phase.md` (Temporal no lugar
  de APScheduler + lock; Ollama no lugar de OpenAI; RAG adicionado).
- [README.md](README.md) e [.env.example](.env.example): novas variáveis, porta 8233, como gerar
  app password do Gmail e chave da OpenWeather, aviso do `down -v` na troca da imagem do Postgres.

## Verificação
1. `docker compose up --build` → todos healthy; `ollama-pull` e `migrate` terminam com 0.
2. UC3: Jobs → "Run now" em `index_manual` (sucesso em `job_runs`); aba Chat → as 5 perguntas de
   teste; regras citam a seção do manual; dados da frota batem com o mapa; 2 mensagens seguidas
   mantêm o contexto.
3. UC4 weather: curl em `/weather?city=London&date=<ontem>`; 2ª chamada vem do cache.
4. UC4 **on demand**: aba Relatórios → São Paulo → execução em `localhost:8233` com 4 activities
   verdes → email com PDF chega em `REPORT_EMAIL_TO`.
5. UC4 **meia-noite**: na UI, Schedules → `daily-report` com próxima execução 00:00 `REPORT_TZ`;
   "Trigger" manual para testar sem esperar; só **um** relatório gerado mesmo com 4 APIs.
6. Retry: `docker compose stop weather`, disparar relatório, ver a activity tentando na UI, subir o
   `weather` e ver o workflow completar sozinho.
