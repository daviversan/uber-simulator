# Uber Simulator — Última fase: Use Cases 3 (IA generativa) e 4 (relatório automatizado)

## Contexto

Última etapa do projeto de aprendizado. O PLANO.md já esboça a Fase 4 (chat com tool calling via
OpenAI) e a Fase 5 (relatório com APScheduler + lock no Redis). Os requisitos novos mudam as duas:

- **UC3:** modelo **local** no Docker (Ollama, sem OpenAI) + chat que combina **tool calling**
  (dados vivos da frota) com **RAG** sobre um "Manual do Motorista" (conhecimento estático).
- **UC4:** relatório gerado **on demand (botão no admin) E automaticamente à meia-noite todos os
  dias**, orquestrado pelo **Temporal**. PDF enviado por **Gmail SMTP**, com clima vindo de um
  **serviço novo** (`weather`) que encapsula a API de clima (**Open-Meteo**; começou como OpenWeather, ver a decisão no 4a). Motoristas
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
                                                              ├─▶ weather ─▶ Open-Meteo API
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

### 3c — RAG do Manual do Motorista — ✅ feito
- Manual em `backend/app/knowledge/manual-motorista.md` (não em `docs/`: o container só enxerga
  `./backend`). Regras fictícias; a seção de sinal descreve o comportamento real do sistema.
- Postgres → `pgvector/pgvector:0.8.7-pg16-bookworm`. **Sem `down -v`**: backup com `pg_dump`,
  troca da imagem e `REINDEX DATABASE` (alpine/musl e debian/glibc ordenam texto diferente;
  índices em texto montados no musl podem ficar inconsistentes no glibc sem nenhum aviso).
- Migration `0002_manual_chunks.py` (`vector(768)`, sem índice HNSW: 21 linhas não precisam).
- `ai/rag.py`: chunks de até 350 caracteres (cortados em frase/item, sempre com o título da
  seção), embeddings em lote, `DELETE`+`INSERT` numa transação. Busca **small-to-big**: compara
  com os chunks pequenos e devolve a seção inteira.
- Job `index_manual` no painel Jobs; `jobs.run` passou a `background=True`.
- Tool `search_manual`, com a instrução de uso (citar a seção, não inventar) dentro do próprio
  resultado, não no system prompt.
- `ai/eval.py`: avaliação repetida (`python -m app.ai.eval`). Resultado final: 12/21.

**Lições que vieram das medições** (o plano errou em três pontos):
- **Modelo de embedding importa mais que qualquer ajuste.** `nomic-embed-text` (inglês) achou o
  trecho certo em 4/8 perguntas em português; `paraphrase-multilingual`, em 8/8. Prefixo de tarefa
  do nomic ajudou só +1.
- **Não existe distância de corte confiável:** perguntas relevantes e fora do assunto tiveram
  distâncias sobrepostas. O corte planejado foi abandonado.
- **Limite de contexto do modelo de embedding:** o `paraphrase-multilingual` lê só 128 tokens e
  corta o resto em silêncio. Chunks de 800 caracteres tinham o final invisível para a busca.
- **Chunk pequeno separa regras que andam juntas** ("menos de 5 min sem sinal não tem
  consequência" sem "após 5 min sai do mapa") → small-to-big.
- **Instrução no system prompt vaza para outras tools:** a regra "responda só com os trechos" fez o
  modelo procurar trechos no resultado do `fleet_summary`. Instrução específica fica junto do dado.
- **Ler as mensagens cruas antes de culpar o modelo:** o "erro inventado" era real (o modelo passou
  `city_id` ao `fleet_summary`, que não aceitava). Tools agora ignoram argumentos desconhecidos.
- **Histórico contamina:** teste repetido com o mesmo `conversation_id` fez o modelo imitar as
  próprias respostas ruins. Eval usa conversa nova a cada rodada.
- O endpoint `/v1` do Ollama ignora `tool_choice="required"` (medido, sem efeito).
- `qwen3:4b` foi testado e descartado: 3,5 GB carregado, o modo "thinking" estoura o timeout em CPU,
  e a máquina (agentes corporativos com load 60–99) não permitiu medição justa. Timeout no cliente
  não cancela a geração no Ollama: a requisição órfã continuou ocupando a CPU.
- Limites aceitos do 3B: perguntas em 1ª pessoa ("se **eu** ficar…") às vezes não chamam a tool;
  perguntas fora do escopo ("capital da França") são respondidas.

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

### 4a — Serviço `weather` (container próprio, pasta `weather/`) — ✅ feito
- FastAPI em `weather/`: `main.py` (endpoints), `openmeteo.py` (único módulo que conhece o provedor),
  `wmo.py` (código do tempo → texto), `errors.py`, `cache.py`, `schemas.py`, `settings.py`, Dockerfile
  com o bloco de certs. `GET /weather?city=London&date=2026-11-15` e `GET /health`.
- Geocoding (`geocoding-api.open-meteo.com/v1/search`, `count=1`, `language=pt`) → Forecast
  (`api.open-meteo.com/v1/forecast`, `start_date=end_date=<dia>`, `timezone=<fuso da cidade>`,
  `wind_speed_unit=ms`) → `WeatherResponse` (`temp_min_c`, `temp_max_c`, `description`,
  `rain_probability_pct`, `precipitation_mm`, `wind_max_ms`).
- Erros: 404 (cidade ou dia sem dados; **não repetir**), 502 (provedor), 504 (timeout). No 4b, o
  Temporal deve tratar 404 como não repetível e 502/504 como repetíveis.
- Cache no Redis: `weather:{cidade}:{dia}` e `weather:geo:{cidade}` (30 dias; coordenadas não mudam).
  Política de TTL (`cache_ttl_seconds(day, now)` em `weather/cache.py`, testes em
  `weather/test_cache_policy.py`): **antes de ontem 30 dias**, **ontem 3 h (provisório)**, **hoje 1 h
  e nunca além da meia-noite local**, **futuro 6 h**. Entradas com formato antigo (`ValidationError`)
  contam como "não achei".
- Sem porta publicada; recebe só `REDIS_URL` (não `env_file`: o `.env` tem a senha do Postgres).
  Sem chave, sem cadastro, nada a configurar.

#### Decisão: Open-Meteo no lugar da OpenWeather (por causa do cartão de crédito)
**Contexto.** O plano original usava a OpenWeather One Call 4.0. Com a chave real, a Geocoding
respondeu 200 mas a One Call respondeu 401: ela (e a 3.0) exige uma assinatura **separada**,
"One Call by Call", que pede **cartão de crédito** mesmo para as 1.000 chamadas/dia gratuitas (e
cobra por chamada acima disso). Num projeto de aprendizado, isso significa dado financeiro de cada
pessoa que clonar o repositório, e risco de cobrança por engano.

**Decisão.** Trocar o provedor para a **Open-Meteo**: gratuita para uso não comercial, **sem chave,
sem cadastro e sem cartão**; limites de 10.000 chamadas/dia e 600/min.

| | OpenWeather One Call | Open-Meteo |
|---|---|---|
| Cartão de crédito | **obrigatório** (assinatura separada) | **não** |
| Chave de API | sim (até 2 h para ativar) | não |
| Cota gratuita | 1.000 chamadas/dia | 10.000 chamadas/dia |
| Uso comercial | permitido (pago) | **só com plano pago** |
| Descrição do tempo | texto pronto (`pt_br`) | só um código WMO: traduzimos em `wmo.py` |
| Chuva do dia | só `rain.1h`, incerto | `precipitation_sum` (mm), `precipitation_probability_max` |
| Datas cobertas | por `start` (unix) | `start_date`/`end_date`, janela ~93 dias atrás a ~15 à frente |

**O que ganhamos:** zero configuração e zero segredos (some a chave que vazava pelos logs, o 503 "sem
chave" e a espera de ativação); cota 10× maior; consulta por data civil, sem conversões de unix
timestamp e `timezone_offset`.

**O que perdemos / custos aceitos:**
- **Termos:** o plano gratuito é só não comercial. Para um projeto de estudo serve; um produto real
  precisaria do plano pago ou de outro provedor.
- **Sem SLA** no plano gratuito.
- **Janela de datas:** fora dela a API responde 400 (`out of allowed range from X to Y`). O serviço
  traduz isso em 404 e repassa a mensagem, em vez de fixar a janela no código.
- **Texto do tempo:** o provedor devolve o código WMO; a tradução para português é nossa
  (`wmo.describe_weather_code`).
- **"Probabilidade de chuva" em dia passado** vem preenchida pelo provedor, mas não faz sentido;
  `summarize` devolve `None` para dias anteriores a hoje (local).
- **Geocoding por `count=1`** confia na ordenação por população. Conferido com as 6 cidades do
  projeto (inclusive Lagos, que existe na Nigéria e em Portugal).

**Por que a troca foi barata:** o provedor está isolado em `openmeteo.py`; o contrato do serviço
(`WeatherResponse`, códigos HTTP, cache) quase não mudou. Foi esse o motivo de isolá-lo desde o início.
(Mudaram: `wind_ms` → `wind_max_ms`, `Place` ganhou `timezone`, as exceções saíram para `errors.py`.)

**Decisões e lições:**
- **Os números do TTL vieram de uma conta, não de intuição:** a cota é de 10.000 chamadas/dia e o
  relatório usa ~12, então TTL curto em previsão quase não custa cota; o limite real é quão velha uma
  previsão pode estar (1 a 3 h). Um "TTL de lookback" mistura duas coisas: até onde se pode consultar o
  passado não é quanto tempo se guarda uma resposta.
- **"Ontem" ≠ "passado":** o relatório pede o dia que fechou há segundos e não sabemos se o provedor já
  tem o dado final. 3 h limita o estrago de guardar um dado incompleto. **Pendente:** comparar a
  resposta às 00:05 e às 06:00; se não mudar, "ontem" passa a valer 30 dias.
- **TTL de "hoje" nunca atravessa a meia-noite (local):** com 24 h fixas, a previsão da manhã de
  ontem ainda estaria no cache quando o relatório da meia-noite pedisse o dia que acabou de fechar.
  E a meia-noite tem de ser a da **cidade**: com a data UTC, às 22h em São Paulo o "hoje" cairia no
  TTL de passado. Por isso `fetch_day` devolve também o `utc_offset_seconds`.
- **Cache é otimização, não dependência:** erro do Redis vira aviso e a resposta sai sem cache.
- **Testes sem rede** (`httpx.MockTransport`): `test_cache_policy.py`, `test_openmeteo.py`,
  `test_service.py`; e `test_openmeteo.py --live` consulta a Open-Meteo de verdade.

📚 **Estude**
- Por que um serviço separado (responsabilidade única, isolar a cota) —
  [Martin Fowler: Microservices](https://martinfowler.com/articles/microservices.html)
- A API usada — [Open-Meteo Forecast API](https://open-meteo.com/en/docs) ·
  [Geocoding API](https://open-meteo.com/en/docs/geocoding-api) ·
  [Termos e limites](https://open-meteo.com/en/terms)
- Código do tempo (WMO) — tabela `weather_code` em [open-meteo.com/en/docs](https://open-meteo.com/en/docs)
- Cliente HTTP assíncrono e timeouts — [HTTPX: Async](https://www.python-httpx.org/async/)
- Cache-aside com TTL — [Microsoft: Cache-Aside pattern](https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside)
- Fuso horário e UTC — [Python: datetime](https://docs.python.org/3/library/datetime.html) ·
  [zoneinfo](https://docs.python.org/3/library/zoneinfo.html)

### 4b — Temporal + worker — ✅ feito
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

**Como ficou (4b):** `backend/app/reports/` com `data.py` (tipos), `activities.py`, `pdf.py`, `workflows.py`,
`worker.py`, `cli.py`, `test_reports.py`; serviços `temporal` (UI em `localhost:8233`) e `report-worker` no compose.
Rodar na mão: `docker compose exec report-worker python -m app.reports.cli --city sao_paulo --date 2026-11-12`.
Testes: `docker compose exec report-worker python -m app.reports.test_reports` (12 testes).

**Decisões e lições (4b):**
- **Km no SQL, não no Python:** um dia tem ~220 mil posições. `LAG() OVER (PARTITION BY driver_id ...)` calcula cada
  trecho no Postgres, que devolve uma linha por motorista (3,6 s para o relatório completo).
- **Bug real, `LEAST(1, NULL) = 1` no Postgres:** a 1ª posição de cada motorista não tem anterior; `LEAST` ignora o
  NULL, a fórmula virava `ASIN(1)` e cada motorista ganhava **20.015 km** (meia volta na Terra). O `CASE` agora
  deixa NULL o trecho sem anterior. Há teste de regressão.
- **Filtro de "salto de GPS" por velocidade foi descartado:** o simulador anda ~58 m/s (tempo acelerado); um teto de
  50 m/s apagava quase todo trecho real. A regra virou **lacuna de tempo**: trecho com mais de `stale_after_s`
  entre as posições é sinal perdido (o motorista saiu do mapa) e não conta como percurso.
- **Sandbox do workflow:** `zoneinfo` não funciona dentro do workflow (o `ZoneInfo` vira um proxy que o `datetime`
  recusa). Falha de workflow não é falha de activity: o Temporal repete a *tarefa* para sempre (o teste ficou
  travado). A conta "ontem no fuso" virou a activity local `yesterday`, que recebe `workflow.now()` e continua
  determinística.
- **Classificação dos erros do clima:** 404 e 422 não repetem (`ApplicationError(non_retryable=True)`; só o 404 vira
  "não encontrado" no PDF); 502, 504, rede e códigos inesperados repetem por até 10 min. Clima faltando não derruba
  o relatório (degradação graciosa); falta de dados do banco derruba.
- **E-mail é at-least-once:** se o Gmail aceitar e a conexão cair antes da confirmação, o retry duplica o e-mail.
  Para um relatório, duplicar é melhor que perder. Senha errada (`SMTPAuthenticationError`) não repete.
- **PDF não passa pelo histórico do Temporal:** a activity grava o arquivo e devolve só o caminho (*claim check*;
  limite de 2 MB por valor). Com mais de um worker em máquinas diferentes, iria para um storage compartilhado.
- **Schedule idempotente:** o worker cria ou atualiza `daily-report` a cada boot (00:00 em `REPORT_TZ`,
  `overlap=SKIP`, `catchup_window=1 dia`). Mudar `REPORT_TZ` no `.env` vale no próximo boot.
- **Verificado:** relatório real de 3 dias; `temporal schedule trigger` completou; com o `weather` parado a activity
  chegou à tentativa 5 e o relatório terminou sozinho quando ele voltou.
- **Pendente:** envio real do e-mail (preencher `SMTP_USER`, `SMTP_PASSWORD` com senha de app e `REPORT_EMAIL_TO`
  no `.env`); ainda não testado com o Gmail de verdade.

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

**Como ficou (4c) — ✅ feito:** `reports/client.py` (cliente Temporal da API), ops `reports.run`, `reports.status` e
`reports.overview` em `rpc.py`, aba "Relatórios" (`reports.js`, `index.html`, `api.js`, CSS).

**Decisões e lições (4c):**
- **"Iniciar" ≠ "executar":** `reports.run` só inicia o workflow e responde na hora com o `workflow_id`; o andamento vem
  de `reports.status` (polling a cada 2 s na aba). A API não segura conexão enquanto o relatório roda.
- **Conexão preguiçosa ao Temporal:** a API conecta no primeiro uso, não no boot. Com o Temporal fora do ar, o mapa e o
  chat seguem normais (`/health` 200) e só a aba responde `temporal_unavailable`; quando ele volta, API e worker
  reconectam sozinhos. Verificado parando e subindo o serviço.
- **`workflow_id` determinístico + `USE_EXISTING`:** `report-{cidade|todas}-{dia}` (+ hash curto do e-mail, sem
  diferenciar maiúsculas; o e-mail não aparece em texto na Temporal UI). Duplo clique acompanha a execução em andamento,
  sem erro e sem relatório duplicado. Com id aleatório (primeira versão) a política nunca agiria. `FAIL` daria erro ao
  admin; `TERMINATE_EXISTING` poderia cortar um e-mail no meio. Terminada a execução, o mesmo id pode rodar de novo.
  O `cli.py` usa o mesmo formato, então CLI e admin compartilham a trava.
- **Armadilha de leitura:** o `run_id` é um UUIDv7 (começa com o relógio). Os 8 primeiros caracteres cobrem ~65 s, então
  dois runs seguidos pareciam o mesmo. Para comparar execuções, olhe o id inteiro ou a lista de runs.
- **Validação no servidor:** cidade conhecida, data ISO e não futura (no fuso do relatório), formato do e-mail.
- **Interface sem `innerHTML`:** textos vindos do servidor (erros, ids) entram por `textContent` (evita XSS).
- **O retry aparece ao vivo:** `pending` em `reports.status` mostra a activity e a tentativa atual.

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
  app password do Gmail, aviso do `down -v` na troca da imagem do Postgres.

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
