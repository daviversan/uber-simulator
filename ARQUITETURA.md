# Arquitetura do Uber Simulator

Documento de referência da arquitetura completa do projeto, incluindo a última fase (use cases 3 e 4).
Para cada componente: o que faz, com quem fala e um conceito para estudar, com fonte.

Documentos relacionados: [README.md](README.md) (como rodar), [last-phase.md](last-phase.md) (plano e
decisões da última fase), [resumo-last-phase.md](resumo-last-phase.md) (material de estudo das etapas 3 e 4).

---

## 1. Visão geral

O sistema simula uma frota de motoristas em tempo real. Tem quatro capacidades, uma por use case:

| Use case | O que entrega | Onde mora |
|---|---|---|
| 1. Localização por coordenadas | O motorista informa latitude/longitude e envia a posição | app do motorista (`/driver`) → WebSocket → API |
| 2. Visão macro da frota | Mapa mundial com todos os motoristas em tempo real, analytics | admin (`/admin`) ← WebSocket ← API ← Redis |
| 3. IA generativa | Chat que consulta a frota (tool calling) e o Manual do Motorista (RAG) com um LLM local | API + Ollama + pgvector |
| 4. Relatório automatizado | PDF por cidade (motoristas + clima), sob demanda e à meia-noite, enviado por e-mail | Temporal + report-worker + serviço weather |

### Diagrama

```
                         ┌──────────────── host (seu Mac) ───────────────────┐
  navegador              │                                                   │
  admin / motorista ─────┼──▶ :8080 nginx ──┬──▶ api_1 ┐                     │
                         │   (balanceador)  ├──▶ api_2 │  FastAPI, idênticas │
  simulador (bots) ──────┼──▶ nginx         ├──▶ api_3 │  e sem estado       │
                         │                  └──▶ api_4 ┘                     │
                         │                        │                          │
                         │      ┌─────────────────┼───────────────┬──────────┼─────┐
                         │      ▼                 ▼               ▼          ▼     │
                         │   redis            postgres         ollama     temporal │
                         │   estado atual,    histórico,       LLM e      :7233    │
                         │   pub/sub, cache,  jobs, vetores    embeddings UI :8233 │
                         │   histórico chat   (pgvector)       (local)       │     │
                         │      ▲                 ▲                          │     │
                         │      │                 │      Schedule 00:00      ▼     │
                         │   weather ◀────────────┼────── report-worker ◀── fila   │
                         │   (FastAPI)            └────── (Temporal worker)        │
                         │      │                              │                   │
                         └──────┼──────────────────────────────┼───────────────────┘
                                ▼                              ▼
                          Open-Meteo API                 smtp.gmail.com
                          (internet)                     (internet)
```

Portas publicadas no host: só `8080` (nginx) e `127.0.0.1:8233` (Temporal UI). Todo o resto fala
pela rede interna do Docker Compose, por nome de serviço (`redis`, `postgres`, `weather`...).

### Princípios que atravessam o projeto

1. **APIs sem estado:** as 4 réplicas são idênticas. Tudo que é compartilhado mora no Redis ou no
   Postgres, então qualquer réplica atende qualquer cliente.
2. **Um transporte só para o navegador:** depois de carregar a página, tudo passa por um único
   WebSocket (`/ws`): posições, eventos e pedidos/respostas (o RPC substitui as rotas REST).
3. **Isolar falhas:** um serviço opcional fora do ar não derruba os outros. O mapa sobe sem o
   Ollama, sem o Temporal e sem o weather; só a funcionalidade dependente reclama.
4. **Um dono por responsabilidade:** só o `weather` fala com o provedor de clima; só o `ingest.py`
   grava posições; só o `report-worker` executa relatórios.

---

## 2. Componentes de infraestrutura

Todos definidos em [docker-compose.yml](docker-compose.yml).

### nginx — porta de entrada e balanceador

- **Função:** recebe tudo em `localhost:8080` e distribui entre `api_1..api_4`. Faz o *upgrade* de HTTP
  para WebSocket em `/ws` e mantém conexões ociosas por até 1 hora.
- **Configuração:** [nginx/nginx.conf](nginx/nginx.conf). Usa `least_conn` (manda para a réplica com menos
  conexões abertas), melhor que round-robin quando as conexões duram tempos diferentes, como WebSockets.
  `max_fails=3 fail_timeout=10s` tira do pool uma réplica que parou de responder.
- **Conecta com:** navegador e simulador (entrada); `api_1..4:8000` (saída).
- **Estude:** balanceamento de carga e proxy de WebSocket.
  Fontes: [nginx: HTTP load balancing](https://nginx.org/en/docs/http/load_balancing.html) ·
  [nginx: WebSocket proxying](https://nginx.org/en/docs/http/websocket.html)

### api_1 .. api_4 — a aplicação (FastAPI)

- **Função:** serve as páginas e arquivos estáticos, o `/health` e o endpoint WebSocket `/ws`. Valida,
  autoriza e executa cada mensagem: grava posições, responde consultas (RPC), roda jobs, conversa com o
  LLM e inicia relatórios no Temporal.
- **Por que 4 réplicas:** demonstrar escala horizontal. Como cada réplica só conhece os próprios sockets,
  eventos são distribuídos entre elas pelo pub/sub do Redis (ver `events.py`).
- **Conecta com:** nginx (entrada); Redis, Postgres, Ollama e Temporal (saída).
- **Estude:** processos sem estado e escala horizontal.
  Fontes: [The Twelve-Factor App: Processes](https://12factor.net/processes) ·
  [FastAPI: WebSockets](https://fastapi.tiangolo.com/advanced/websockets/)

### redis — memória compartilhada e mensageria

- **Função:** cinco usos distintos, cada um com suas chaves.

  | Uso | Chaves | Quem usa |
  |---|---|---|
  | Estado atual da frota | `drivers:last` (hash), `drivers:geo` (índice geoespacial) | `store.py` |
  | Pub/sub entre réplicas | canal `positions` | `events.py` |
  | Controle do simulador | canal `sim:cmd`, hash `sim:state` | `rpc.py`, `simulator.py` |
  | Cache de consultas | `analytics:*` (5 s), `weather:*` (TTL por tipo de dia) | `cache.py`, `weather/cache.py` |
  | Histórico do chat | `chat:{conversation_id}` (expira em 1 h) | `ai/agent.py` |

- **Conecta com:** APIs, simulador e weather.
- **Estude:** pub/sub e índices geoespaciais.
  Fontes: [Redis: Pub/Sub](https://redis.io/docs/latest/develop/interact/pubsub/) ·
  [Redis: Geospatial](https://redis.io/docs/latest/develop/data-types/geospatial/)

### postgres (com pgvector) — memória de longo prazo

- **Função:** guarda o que precisa sobreviver e ser consultado depois.

  | Tabela | Conteúdo | Escrita por |
  |---|---|---|
  | `drivers` | um registro por motorista (primeiro e último sinal) | `ingest.py` |
  | `positions` | histórico de posições, só INSERT (~220 mil linhas por dia de simulação) | `ingest.py` |
  | `job_runs` | cada execução de job do painel Jobs | `jobs.py` |
  | `manual_chunks` | trechos do Manual do Motorista + embedding `vector(768)` | `ai/rag.py` |

- **Imagem:** `pgvector/pgvector` (Postgres 16 + extensão de vetores). Busca por similaridade com o
  operador de distância de cosseno `<=>`.
- **Conecta com:** APIs, `migrate` e `report-worker`.
- **Estude:** busca vetorial no Postgres e funções de janela (o km do relatório usa `LAG() OVER`).
  Fontes: [pgvector](https://github.com/pgvector/pgvector) ·
  [PostgreSQL: Window Functions](https://www.postgresql.org/docs/current/tutorial-window.html)

### migrate — migrations antes de tudo

- **Função:** serviço *one-shot* que roda `alembic upgrade head` e termina. As APIs só sobem depois que
  ele termina com sucesso (`service_completed_successfully`), então ninguém encontra o banco sem tabelas.
- **Estude:** migrations versionadas e ordem de inicialização.
  Fontes: [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html) ·
  [Docker: Control startup order](https://docs.docker.com/compose/how-tos/startup-order/)

### ollama e ollama-pull — LLM local (use case 3)

- **Função:** o `ollama` roda os modelos na CPU do container: `qwen2.5:3b` (chat e tool calling) e
  `paraphrase-multilingual` (embeddings de 768 dimensões, para o RAG). Expõe uma API compatível com a da
  OpenAI em `/v1`, por isso a API usa o SDK `openai` apontado para `http://ollama:11434/v1`.
  O `ollama-pull` é *one-shot*: baixa os modelos para o volume e termina.
- **Isolamento:** as APIs não dependem do `ollama-pull`. O mapa sobe na hora; o chat fica disponível
  quando o download (~2,2 GB) termina. A porta 11434 não é publicada (o Ollama não tem autenticação).
- **Conecta com:** APIs (chat e RAG).
- **Estude:** LLM local, quantização e API compatível com OpenAI.
  Fontes: [Ollama](https://github.com/ollama/ollama) ·
  [Ollama: OpenAI compatibility](https://github.com/ollama/ollama/blob/main/docs/openai.md)

### simulator — frota de bots

- **Função:** cada bot é uma task asyncio que percorre uma rota de ida e volta na sua cidade e envia a
  posição a cada tick, pelo mesmo WebSocket que um motorista humano usa (via nginx, papel `sim`).
  Recebe comandos do painel Simulação pelo canal Redis `sim:cmd` e publica o próprio estado em `sim:state`.
- **Réplica única:** guarda os bots em memória; duas réplicas receberiam o mesmo "spawn 10" e criariam 20.
- **Conecta com:** nginx (posições) e Redis (comandos e estado).
- **Estude:** concorrência com asyncio (uma task por bot).
  Fonte: [Python: Coroutines and Tasks](https://docs.python.org/3/library/asyncio-task.html)

### weather — serviço de clima (use case 4)

- **Função:** responde `GET /weather?city=London&date=2026-11-15` com mínima/máxima, descrição, chuva e
  vento do dia, no calendário local da cidade. É o único serviço que fala com o provedor de clima.
- **Provedor:** [Open-Meteo](https://open-meteo.com) (gratuita, sem chave nem cartão). O plano original era
  a OpenWeather One Call 4.0, que exige assinatura com cartão de crédito (decisão registrada em
  `last-phase.md`, passo 4a).
- **Cache-aside no Redis** com TTL por tipo de dia: antes de ontem 30 dias, ontem 3 h, hoje 1 h (nunca além
  da meia-noite local), futuro 6 h. Se o Redis cair, o serviço continua respondendo sem cache.
- **Contrato de erros:** 404 (cidade ou dia sem dados: não adianta repetir), 422 (parâmetro inválido),
  502 (provedor falhou), 504 (provedor demorou). O worker usa esses códigos para decidir se repete.
- **Conecta com:** Redis (cache), Open-Meteo (internet); é chamado pelo `report-worker`. Sem porta publicada.
- **Estude:** microsserviços (responsabilidade única) e cache-aside.
  Fontes: [Martin Fowler: Microservices](https://martinfowler.com/articles/microservices.html) ·
  [Microsoft: Cache-Aside pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside)

### temporal — orquestrador de workflows (use case 4)

- **Função:** guarda o histórico de cada execução de relatório e as filas de tarefas, e mantém a
  **Schedule** `daily-report` (00:00 em `REPORT_TZ`, todas as cidades, dia = ontem). Não executa código do
  projeto: quem executa é o worker.
- **Modo dev:** um único processo (`server start-dev`) com banco SQLite e UI web. Em produção seria um
  cluster com Postgres ou Cassandra. A UI só é publicada em `127.0.0.1` (não tem login).
- **Por que Temporal e não um agendador dentro da API:** com 4 réplicas, um agendador interno dispararia
  4 vezes. A Schedule mora no servidor e dispara uma vez; se o worker estiver fora, a tarefa espera na fila.
- **Conecta com:** APIs (iniciar e consultar relatórios) e `report-worker` (executar), na porta 7233.
- **Estude:** execução durável: workflow, activity, worker e Schedule.
  Fontes: [Temporal: Workflows](https://docs.temporal.io/workflows) ·
  [Temporal: Schedules](https://docs.temporal.io/schedules)

### report-worker — executor dos relatórios (use case 4)

- **Função:** processo que *puxa* tarefas da fila `reports` e executa o `CityReportWorkflow` e suas
  activities: consulta o Postgres, chama o weather, gera o PDF e envia por Gmail SMTP. Ao subir, cria ou
  atualiza a Schedule (idempotente).
- **Mesma imagem do backend:** reusa `db.py`, `models.py`, `cities.py`, `geo.py` e `settings.py`, como o `migrate`.
- **Não depende do weather de propósito:** se o weather estiver fora, a activity de clima repete (até 10 min)
  e o relatório termina sozinho quando ele volta.
- **Conecta com:** Temporal, Postgres, weather e `smtp.gmail.com:587` (STARTTLS).
- **Estude:** retries, idempotência e entrega *at-least-once*.
  Fontes: [Temporal: Activities](https://docs.temporal.io/activities) ·
  [Temporal: Retry policies](https://docs.temporal.io/encyclopedia/retry-policies)

### Serviços externos

| Serviço | Quem chama | Para quê |
|---|---|---|
| Open-Meteo (geocoding e forecast) | `weather` | coordenadas e clima do dia |
| Gmail SMTP | `report-worker` | envio do PDF (senha de app) |
| Tiles do OpenStreetMap, Leaflet e Chart.js (CDN) | navegador | mapa-base, mapa interativo e gráfico |

---

## 3. Como os componentes se conectam

### Tabela de conexões

| De | Para | Protocolo | Para quê |
|---|---|---|---|
| navegador | nginx `:8080` | HTTP | páginas e arquivos estáticos |
| navegador, simulador | nginx `/ws` | WebSocket | posições, eventos e RPC |
| nginx | `api_*:8000` | HTTP / WebSocket | balanceamento (`least_conn`) |
| API | redis `:6379` | RESP | estado atual, pub/sub, cache, histórico do chat |
| API | postgres `:5432` | SQL (asyncpg) | histórico, jobs, busca vetorial |
| API | ollama `:11434/v1` | HTTP (API OpenAI) | chat e embeddings |
| API | temporal `:7233` | gRPC | iniciar e consultar relatórios |
| simulador | redis | RESP | comandos (`sim:cmd`) e estado (`sim:state`) |
| report-worker | temporal `:7233` | gRPC | puxar tarefas da fila `reports` |
| report-worker | postgres | SQL | motoristas e km do dia |
| report-worker | weather `:8000` | HTTP | clima por cidade e dia |
| report-worker | smtp.gmail.com `:587` | SMTP + STARTTLS | envio do PDF |
| weather | redis | RESP | cache das respostas |
| weather | Open-Meteo | HTTPS | geocoding e previsão |

### Fluxo 1: uma posição chega ao mapa (use cases 1 e 2)

```
motorista (navegador) ─ws: position─▶ nginx ─▶ api_2
api_2: ingest.py
   ├─ moveu ≥ 10 m?  sim ─▶ Redis drivers:last + drivers:geo     (estado atual)
   │                       ─▶ Redis PUBLISH positions             (avisa as 4 réplicas)
   │                       ─▶ Postgres INSERT positions           (histórico)
   └─                 não ─▶ só renova o horário (heartbeat)
api_1..api_4: events.fanout escuta "positions"
   ─▶ ws.py manda a cada admin conectado nela, se a posição estiver no retângulo visível (bbox)
admin (navegador): fleet.js guarda o estado ─▶ map.js redesenha a cada frame
```

### Fluxo 2: uma pergunta no chat (use case 3)

```
admin ─ws: request chat.send─▶ API (task em segundo plano, para não travar o socket)
agent.py: histórico chat:{id} do Redis + system prompt + pergunta
   loop (até 5 voltas):
     Ollama (qwen2.5:3b) ─▶ pede uma tool?  ─sim─▶ tools.py executa
         fleet_summary / drivers_in_city / find_nearby_drivers / get_driver_status ─▶ Redis
         search_manual ─▶ embedding da pergunta (Ollama) ─▶ pgvector <=> ─▶ seção inteira do manual
       resultado volta ao modelo como mensagem de tool
     ─não─▶ resposta final em texto
salva o histórico no Redis (expira em 1 h) ─▶ resposta ao admin (+ motorista citado, que o mapa centraliza)
```

### Fluxo 3: relatório da meia-noite (use case 4)

```
temporal: Schedule daily-report dispara às 00:00 (REPORT_TZ) ─▶ fila "reports"
report-worker executa CityReportWorkflow:
  1. yesterday            (activity local: "ontem" no fuso)
  2. fetch_drivers         ─▶ Postgres: km por motorista com LAG(), cidade pela posição média
  3. fetch_weather × 6     ─▶ weather ─▶ Redis/Open-Meteo     (em paralelo; repete se falhar)
  4. render_pdf            ─▶ arquivo em backend/reports-out/ (devolve só o caminho)
  5. send_email            ─▶ Gmail SMTP com o PDF anexado
Cada passo concluído fica gravado no histórico do Temporal: se o worker cair, retoma do passo seguinte.
```

### Fluxo 4: relatório sob demanda (use case 4)

```
admin, aba Relatórios ─ws: reports.run─▶ API ─▶ client.start_workflow(id = report-{cidade}-{dia})
   resposta imediata com o workflow_id (a API não espera o PDF)
admin consulta reports.status a cada 2 s ─▶ API ─▶ temporal describe()
   rodando: activity pendente e nº da tentativa  │  concluído: motoristas, PDF, e-mail
O mesmo workflow do fluxo 3 é executado pelo report-worker.
```

---

## 4. Arquivos por domínio

### Infraestrutura e operação

| Arquivo | Função |
|---|---|
| `docker-compose.yml` | Define os 14 serviços, a rede interna, volumes, healthchecks e a ordem de inicialização |
| `nginx/nginx.conf` | Balanceamento entre as 4 APIs e proxy de WebSocket |
| `backend/Dockerfile` | Imagem da API, do `migrate` e do `report-worker` (certificados do proxy corporativo, usuário não-root) |
| `ollama/Dockerfile` | Imagem do Ollama com os certificados do proxy (sem eles o download dos modelos falha) |
| `simulator/Dockerfile`, `weather/Dockerfile` | Imagens do simulador e do serviço de clima |
| `.env.example` | Variáveis de configuração (banco, modelos, fuso do relatório, SMTP) |
| `*/requirements.txt` | Dependências fixadas por serviço |
| `.gitignore`, `*/.dockerignore` | O que não vai para o git nem para a imagem (`.env`, certificados, PDFs) |

**Estude:** healthchecks e dependências entre serviços —
[Compose: healthcheck](https://docs.docker.com/reference/compose-file/services/#healthcheck).

### Backend: núcleo de tempo real (`backend/app/`)

| Arquivo | Função |
|---|---|
| `main.py` | Ponto de entrada: abre o Redis no *lifespan*, inicia o fanout, serve páginas, `/health` e `/ws` |
| `ws_handler.py` | Ciclo de vida de cada socket: `join` define o papel (admin, driver, sim); valida, autoriza e despacha mensagens; entrega o snapshot inicial |
| `ws.py` | Registro dos sockets DESTA réplica e entrega filtrada pelo retângulo visível do mapa (bbox) |
| `rpc.py` | Pedido/resposta sobre o WebSocket: cada op é uma função com `@op` e papéis permitidos (nega por padrão). Ops de frota, simulação, analytics, jobs, chat e relatórios |
| `ingest.py` | Único caminho de escrita de uma posição: filtro de movimento (10 m), heartbeat, Redis, pub/sub e Postgres |
| `events.py` | Fanout: publica eventos no Redis e repassa a todos os admins de todas as réplicas |
| `store.py` | Estado atual no Redis (hash + índice geoespacial) |
| `schemas.py` | Formatos validados com pydantic (mensagens do WebSocket, telemetria, comandos) |
| `settings.py` | Configuração por variáveis de ambiente, validada no boot (ex.: fuso do relatório) |
| `geo.py`, `cities.py` | Distância haversine; cidades conhecidas e "cidade mais próxima" |
| `jobs.py` | Jobs do painel: limpar motoristas inativos e reindexar o manual; cada execução vira linha em `job_runs` |

**Estude:** validação na fronteira e autorização por papel —
[Pydantic: Models](https://docs.pydantic.dev/latest/concepts/models/) ·
[FastAPI: Lifespan events](https://fastapi.tiangolo.com/advanced/events/).

### Dados (`backend/`)

| Arquivo | Função |
|---|---|
| `app/db.py` | Engine assíncrona do SQLAlchemy com pool por réplica (4 × 10 = até 40 conexões) |
| `app/models.py` | Tabelas: `drivers`, `positions`, `job_runs`, `manual_chunks` |
| `alembic/versions/0001_initial.py` | Schema inicial (drivers, positions, job_runs) |
| `alembic/versions/0002_manual_chunks.py` | Extensão `vector` e tabela dos trechos do manual |
| `app/analytics.py` | Consultas do painel Analytics (ativos, por cidade, série temporal), com cache de 5 s |
| `app/cache.py` | Cache-aside genérico no Redis |

**Estude:** SQLAlchemy assíncrono —
[SQLAlchemy: Asyncio](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html).

### IA generativa (`backend/app/ai/`, use case 3)

| Arquivo | Função |
|---|---|
| `llm.py` | Cliente único do LLM (SDK `openai` apontado para o Ollama), usado pelo chat e pelo RAG |
| `agent.py` | Loop do agente: modelo decide a tool, o código executa, até 5 voltas; histórico no Redis |
| `tools.py` | Tools e seus JSON Schemas: `fleet_summary`, `drivers_in_city`, `find_nearby_drivers`, `get_driver_status`, `search_manual` |
| `rag.py` | Indexa o manual (trechos de até 350 caracteres + título da seção → embeddings → Postgres) e busca por similaridade, devolvendo a seção inteira (*small-to-big*) |
| `eval.py` | Avaliação repetida: cada pergunta N vezes, com checagem automática (modelos não são determinísticos) |
| `knowledge/manual-motorista.md` | Base de conhecimento do RAG (regras fictícias por seção) |

**Estude:** tool calling e RAG —
[OpenAI: Function calling](https://platform.openai.com/docs/guides/function-calling) ·
[Anthropic: Building effective agents](https://www.anthropic.com/research/building-effective-agents) ·
[Pinecone: Retrieval-Augmented Generation](https://www.pinecone.io/learn/retrieval-augmented-generation/).

### Relatórios e orquestração (`backend/app/reports/`, use case 4)

| Arquivo | Função |
|---|---|
| `data.py` | Tipos que viajam entre workflow e activities (viram JSON no histórico do Temporal) |
| `workflows.py` | `CityReportWorkflow`: a ordem dos passos, as políticas de retry e a degradação (clima faltando não derruba o relatório). Determinístico: sem rede, disco nem relógio próprio |
| `activities.py` | O trabalho com efeito colateral: `yesterday`, `fetch_drivers` (SQL com `LAG`), `fetch_weather` (classifica erros em repetíveis ou não), `render_pdf`, `send_email` |
| `pdf.py` | Monta o PDF com fpdf2 (função pura, testável sem Temporal) |
| `worker.py` | Processo do worker: registra workflow e activities, cria ou atualiza a Schedule `daily-report` |
| `client.py` | Lado cliente usado pela API: conexão preguiçosa, `start_report` (id determinístico + `USE_EXISTING`), status e visão geral |
| `cli.py` | Disparo manual pela linha de comando |
| `test_reports.py` | 13 testes: funções puras, SQL com rollback, workflow real com activities falsas |

**Estude:** determinismo e idempotência —
[Temporal: Workflow ID](https://docs.temporal.io/workflow-execution/workflowid-runid) ·
[Temporal Python: Temporal Client](https://docs.temporal.io/develop/python/temporal-client) ·
[fpdf2: Tutorial](https://py-pdf.github.io/fpdf2/Tutorial.html) ·
[Python: email examples](https://docs.python.org/3/library/email.examples.html).

### Serviço de clima (`weather/`, use case 4)

| Arquivo | Função |
|---|---|
| `main.py` | Endpoints `/weather` e `/health`; traduz exceções do domínio em códigos HTTP |
| `openmeteo.py` | Único módulo que conhece o provedor: geocoding, previsão diária e conversão para o formato do serviço |
| `wmo.py` | Traduz o código WMO do tempo para texto em português |
| `errors.py` | Exceções independentes do provedor (`CityNotFound`, `NoDataForDate`, `UpstreamError`) |
| `cache.py` | Cache-aside e a política de TTL por tipo de dia |
| `schemas.py`, `settings.py` | Formato da resposta e configuração |
| `fake_provider.py`, `test_*.py` | Provedor falso (`httpx.MockTransport`) e 39 testes, mais o modo `--live` |

**Estude:** testes com dublês de rede —
[HTTPX: Mock transport](https://www.python-httpx.org/advanced/transports/#mock-transports).

### Frontend (`backend/app/static/`)

Servido pela própria API, sem build: JavaScript em módulos ES, Leaflet para mapas.

| Arquivo | Função |
|---|---|
| `shared/socket.js` | Cliente WebSocket fino: conecta, envia/recebe JSON, vários ouvintes. Não reconecta sozinho: se cair, a página pede para recarregar |
| `shared/rpc.js` | Pedido/resposta sobre o WebSocket (correlaciona respostas por `id`, com timeout) |
| `shared/connection.js` | Monta socket + RPC e o indicador de conexão, igual nas duas telas |
| `shared/basemap.js`, `shared/geo.js` | Mapa-base do OpenStreetMap; matemática geográfica pura |
| `admin/js/main.js` | Abas, recebimento do stream da frota e render loop (`requestAnimationFrame`) |
| `admin/js/api.js` | Todas as ops que o admin chama, num lugar só |
| `admin/js/fleet.js`, `admin/js/map.js` | Cópia local da frota (posição anterior e atual) e desenho dos marcadores, interpolando entre as duas a cada frame |
| `admin/js/sim.js`, `analytics.js`, `jobs.js`, `chat.js`, `reports.js` | Painéis Simulação, Analytics, Jobs, Chat e Relatórios |
| `driver/js/join.js` | Tela de entrada: latitude/longitude (ou centro de uma cidade), validação |
| `driver/js/drive.js`, `controls.js`, `autodrive.js` | Movimento manual (teclado, arrasto) e modo Auto |
| `driver/js/publisher.js` | Decide QUANDO enviar: intervalo mínimo, filtro de movimento e heartbeat |
| `driver/js/session.js` | Identidade do motorista e handshake de entrada |

**Estude:** WebSockets no navegador, render loop e XSS —
[MDN: WebSockets API](https://developer.mozilla.org/en-US/docs/Web/API/WebSockets_API) ·
[MDN: requestAnimationFrame](https://developer.mozilla.org/en-US/docs/Web/API/Window/requestAnimationFrame) ·
[OWASP: Cross Site Scripting](https://owasp.org/www-community/attacks/xss/).

### Simulador (`simulator/`)

| Arquivo | Função |
|---|---|
| `simulator.py` | Entrypoint: estado dos bots, comandos do canal `sim:cmd`, publica `sim:state` |
| `driver.py` | Um bot: percorre a rota da cidade em loop e envia a posição a cada tick |
| `telemetry.py` | Conexão WebSocket compartilhada com a API (papel `sim`) |
| `cities.py` | Pontos de início e fim de cada rota (lista própria: imagens separadas não compartilham código) |

### Documentação

| Arquivo | Conteúdo |
|---|---|
| `README.md` | Como rodar, testar e configurar cada serviço |
| `last-phase.md` | Plano e decisões dos use cases 3 e 4, passo a passo |
| `resumo-last-phase.md` | Material de estudo das etapas 3, 4b e 4c |
| `ARQUITETURA.md` | Este documento |

---

## 5. Decisões arquiteturais principais

| Decisão | Alternativa descartada | Motivo |
|---|---|---|
| WebSocket único com RPC | REST + WebSocket | Um transporte, uma autenticação por papel, uma ordem de mensagens |
| Redis para estado atual, Postgres para histórico | Só Postgres | Leitura O(1) e busca geoespacial em memória; o histórico cresce sem pesar no tempo real |
| Pub/sub do Redis entre réplicas | Sticky sessions no nginx | Qualquer réplica entrega a qualquer admin; nenhuma é especial |
| LLM local (Ollama) | API da OpenAI | Sem custo nem envio de dados para fora; mesmo SDK, troca por variável de ambiente |
| Tool calling + RAG | Só um dos dois | Dados vivos mudam a cada segundo (tool); regras são texto estático (RAG) |
| Temporal | Agendador dentro da API | Uma execução por Schedule mesmo com 4 réplicas; retries e retomada após queda |
| Serviço de clima separado | Chamar o provedor do worker | Um dono para o provedor, a cota e o cache; troca de provedor afetou só um módulo |
| Open-Meteo | OpenWeather One Call 4.0 | A One Call exige cartão de crédito; a Open-Meteo é gratuita sem cadastro (uso não comercial) |
| PDF em disco, caminho no histórico | Bytes no histórico do Temporal | O histórico tem limite de tamanho (*claim check*) |

## 6. Limitações conhecidas

- **Autenticação:** o papel (`admin`, `driver`) é declarado pelo próprio cliente no `join`; não há login.
- **Temporal em modo dev:** um processo com SQLite; não é alta disponibilidade.
- **PDF em disco local:** funciona com um worker; com vários em máquinas diferentes, precisaria de um storage compartilhado.
- **E-mail at-least-once:** uma falha de rede depois do aceite pelo Gmail pode gerar e-mail duplicado.
- **Open-Meteo:** plano gratuito só para uso não comercial e sem SLA; datas limitadas a uma janela (~93 dias atrás a ~15 à frente).
- **LLM em CPU:** respostas do chat levam de segundos a ~1 minuto no Docker do Mac.
- **GPS do dispositivo:** o motorista informa as coordenadas manualmente; a API de geolocalização do navegador não é usada.
