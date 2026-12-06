# Uber Simulator

Simula uma frota de motoristas em tempo real. Tem duas telas: um **admin**, que vê
todos os motoristas num mapa mundial e controla a simulação, e um **app de motorista**,
em que uma pessoa entra no mapa e dirige.

## Como rodar

```bash
cp .env.example .env        # só na primeira vez
docker compose up --build
```

| Tela | URL |
|---|---|
| Admin | http://localhost:8080/admin |
| Motorista | http://localhost:8080/driver |
| Saúde da API | http://localhost:8080/health |

Abra as duas lado a lado. Os bots do simulador já aparecem no admin (azuis). Entre
como motorista e mova-se pelas setas, pelo arrasto do marcador ou pelo modo Auto: o
marcador laranja se move no admin.

Para recomeçar do zero, inclusive o banco: `docker compose down -v`.

### LLM local (Ollama)

O primeiro `docker compose up` baixa ~2,2 GB de modelos (`ollama-pull`); os seguintes só conferem
a versão. As APIs não esperam o download: o mapa sobe na hora e o chat fica disponível quando o
pull termina (`docker compose logs -f ollama-pull`).

- Docker no Mac não usa a GPU: o modelo roda em CPU (~5–15 tokens/s). Reserve ≥ 8 GB de RAM
  para o Docker Desktop.
- A porta do Ollama não é publicada (ele não tem autenticação). Para testar:
  `docker compose exec ollama ollama run qwen2.5:3b "olá"`.
- Para trocar de modelo, mude `LLM_MODEL`/`EMBED_MODEL` no `.env` e rode `docker compose up ollama-pull`.
- O chat consulta o Manual do Motorista (RAG). Depois do primeiro `up`, rode o job
  `index_manual` no painel Jobs (ou de novo sempre que editar o manual).
- Avaliar o chat (cada pergunta 3 vezes): `docker compose exec api_1 python -m app.ai.eval`.

### Volume do Postgres criado antes do pgvector

O Postgres passou de `postgres:16-alpine` para `pgvector/pgvector` (Debian). Quem já tinha o volume
precisa reconstruir os índices uma vez, porque musl e glibc ordenam texto de forma diferente:

```
docker compose exec postgres sh -c 'pg_dump -U $POSTGRES_USER -d $POSTGRES_DB -Fc' > backup.dump
docker compose up -d postgres
docker compose exec postgres sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB -c "REINDEX DATABASE $POSTGRES_DB"'
```

Volume novo (clone limpo) não precisa de nada.

### Serviço de clima (weather)

Único serviço que fala com o provedor de clima ([Open-Meteo](https://open-meteo.com)). Sem porta
publicada (o cache fica no Redis e qualquer processo do host poderia gastar a cota). Para testar:

```
docker compose exec api_1 python -c "import urllib.request as u; print(u.urlopen('http://weather:8000/weather?city=London&date=2026-11-15').read().decode())"
```

- **Não precisa de chave, cadastro nem cartão**: nada a configurar no `.env`. Limite gratuito: 10.000
  chamadas/dia (uso não comercial). Por que a Open-Meteo e não a OpenWeather: a One Call da
  OpenWeather exige assinatura com cartão de crédito (ver `ARQUITETURA.md`, seção 5).
- A API só cobre uma janela de datas (hoje: ~93 dias atrás até ~15 à frente). Fora dela o serviço
  responde 404 e a mensagem informa a janela real.
- Respostas: 404 (cidade ou dia sem dados), 422 (parâmetros), 502 (provedor com erro), 504
  (provedor demorou). O cabeçalho `X-Cache` diz `HIT` ou `MISS`.
- O `date` é o dia no calendário **local** da cidade.
- Testes (sem rede): `docker compose exec weather python test_cache_policy.py`, `test_openmeteo.py`
  e `test_service.py`. Com `--live` o `test_openmeteo.py` consulta a API de verdade.

### Relatório diário (Temporal)

O `report-worker` executa o `CityReportWorkflow` (motoristas por cidade + clima, PDF por e-mail). A Schedule
`daily-report` o dispara à **00:00 de `REPORT_TZ`** para todas as cidades, com o dia anterior. UI do Temporal:
http://localhost:8233 (só em localhost: não tem login).

```
docker compose exec report-worker python -m app.reports.cli --city sao_paulo --date 2026-11-12
docker compose exec temporal temporal schedule trigger --schedule-id daily-report --address localhost:7233
docker compose exec report-worker python -m app.reports.test_reports
```

- No admin, a aba **Relatórios** gera sob demanda (cidade ou todas, data, e-mail opcional) e mostra o andamento.
  Pedir o mesmo relatório (cidade, dia, e-mail) de novo enquanto roda acompanha a mesma execução.
- O PDF é gravado em `backend/reports-out/`. Sem `SMTP_USER`/`REPORT_EMAIL_TO` no `.env`, o e-mail é pulado.
- Gmail: `SMTP_PASSWORD` é uma **senha de app** (myaccount.google.com/apppasswords, exige verificação em 2 etapas).
- Se o `weather` cair, o relatório espera (até 10 min) e termina sozinho quando ele volta.

## Arquitetura

```
 navegador (admin / motorista)       simulador (bots)
            │  WebSocket                  │  WebSocket (1 socket para todos os bots)
            ▼                             ▼
         ┌───────────── nginx :8080 (load balancer) ─────────────┐
         ▼              ▼              ▼              ▼
       api_1          api_2          api_3          api_4      ← iguais e sem estado
         └──────────────┴──────┬───────┴──────────────┘
                 ┌─────────────┴──────────────┐
                 ▼                            ▼
               Redis                       Postgres
   estado atual, pub/sub, cache      histórico de posições e jobs
```

- **Só WebSocket.** Telas e simulador falam com a API por um único endpoint, `/ws`.
  O HTTP serve apenas as páginas, os arquivos estáticos e o `/health`.
- **4 instâncias da API.** O nginx distribui as conexões (`least_conn`). Nenhuma
  instância guarda dado compartilhado na memória: o estado atual fica no Redis e o
  histórico no Postgres.
- **Fanout.** Cada instância só conhece os próprios sockets. Quem recebe uma posição
  a publica no canal `positions` do Redis. Todas as instâncias escutam esse canal e
  repassam o evento aos admins conectados nelas.

## O caminho de uma posição

1. O motorista se move. `publisher.js` decide se vale enviar: no máximo 1 por
   segundo, e só se andou ≥ 10 m ou se passaram 30 s (heartbeat).
2. O navegador manda `{"type":"position","lat":…,"lon":…}` pelo WebSocket.
3. `ws_handler.py` valida a mensagem e confere se o papel `driver` pode mandá-la.
4. `ingest.py` grava a posição no Redis, publica no canal `positions` e insere no
   Postgres. Se o motorista andou menos de 10 m, a mensagem conta só como heartbeat:
   renova o horário, mas não publica nem grava histórico.
5. `events.py`, em cada instância, recebe a publicação e chama `ws.py` → `broadcast`,
   que envia aos admins cuja área visível do mapa contém o ponto.
6. O admin atualiza `fleet.js`, e `map.js` anima o marcador até o novo ponto.

## Protocolo WebSocket

Toda mensagem é JSON com um campo `type`. A primeira mensagem do cliente é sempre `join`.

| Papel | Join | Pode mandar depois |
|---|---|---|
| admin | `{"type":"join","role":"admin"}` → recebe `snapshot` | `subscribe` (área do mapa), `request` |
| driver | `{"type":"join","role":"driver","driver_id","lat","lon"}` → `joined` | `position`, `request` (só ops liberadas) |
| sim | `{"type":"join","role":"sim"}` → `joined` | `sim_position` |

O servidor envia `handshake` (ao conectar), `snapshot`, `position`, `driver_removed`,
`response` e `error`. Erros nunca fecham a conexão.

**Pedido/resposta** (substitui o REST): `{"type":"request","id":"1","op":"jobs.list","payload":{}}`
recebe `{"type":"response","id":"1","ok":true,"data":[…]}`. As ops ficam em `rpc.py`:

| Op | Quem pode |
|---|---|
| `cities.list` | todos, inclusive antes do join |
| `drivers.nearby`, `drivers.history` | admin |
| `analytics.summary`, `analytics.by_city`, `analytics.timeseries` | admin (cache de 5 s) |
| `simulation.state`, `simulation.command` | admin |
| `jobs.list`, `jobs.run` | admin |

## Mapa dos arquivos

### Infraestrutura

| Arquivo | O que faz |
|---|---|
| `docker-compose.yml` | Sobe Redis, Postgres, `migrate` (cria as tabelas e termina), 4 APIs, nginx, simulador, `ollama` (LLM local) e `ollama-pull` (baixa os modelos e termina). |
| `nginx/nginx.conf` | Load balancer: distribui HTTP e WebSocket entre as 4 APIs. |
| `.env.example` | Modelo do `.env`: senha do Postgres e limites do filtro de movimento. |
| `backend/Dockerfile`, `simulator/Dockerfile` | Imagens Python. `certs/` serve para proxy corporativo (Zscaler). |
| `ollama/Dockerfile` | Servidor de LLM local com o certificado do proxy (quem baixa os modelos é o servidor). |
| `backend/app/reports/` | Relatório diário: `workflows.py` (a receita), `activities.py` (banco, clima, PDF, e-mail), `worker.py` (processo + Schedule), `cli.py`, `pdf.py`, `data.py`. |
| `weather/` | Serviço de clima (FastAPI): `main.py` (endpoints), `openmeteo.py` (cliente da Open-Meteo), `wmo.py` (código do tempo -> texto), `errors.py`, `cache.py` (Redis), `schemas.py`, `settings.py`. |

### Backend (`backend/app/`)

| Arquivo | O que faz |
|---|---|
| `main.py` | Cria o app FastAPI, as rotas das páginas, o `/health` e o `/ws`. Inicia o fanout ao subir. |
| `settings.py` | Configuração lida do ambiente (URLs, filtro de movimento, modelos do LLM). |
| `ai/llm.py` | Cliente do LLM (SDK `openai` falando com o Ollama), usado pelo chat e pelo RAG. |
| `ai/tools.py` | Tools que o LLM pode chamar (resumo da frota, motoristas por cidade, perto de um ponto, status, busca no manual) e seus schemas. |
| `ai/agent.py` | Loop do agente: modelo ↔ tools até a resposta final; histórico da conversa no Redis. |
| `ai/rag.py` | RAG: corta o manual em trechos, gera embeddings e busca por similaridade no pgvector (devolve a seção inteira). |
| `ai/eval.py` | Avaliação repetida do chat (`python -m app.ai.eval`). |
| `knowledge/manual-motorista.md` | Manual do Motorista (regras fictícias) consultado pelo chat. |
| `ws_handler.py` | Recebe cada mensagem do WebSocket: valida, autoriza por papel e despacha. |
| `ws.py` | `ConnectionManager`: sockets desta instância, área visível de cada admin, `broadcast`. |
| `rpc.py` | Registro das ops de pedido/resposta e de quem pode chamar cada uma. Ops lentas (`background=True`, ex.: `chat.send`) não travam o socket. |
| `schemas.py` | Modelos pydantic das mensagens e dos comandos do simulador (uniões discriminadas por `type`). |
| `ingest.py` | Grava uma posição: Redis + pub/sub + Postgres, com a regra do heartbeat. |
| `events.py` | Pub/sub do Redis: publicar posição/remoção e o loop de fanout. |
| `store.py` | Estado atual no Redis: hash com a última posição + índice geográfico. |
| `db.py`, `models.py` | Conexão com o Postgres e as tabelas `drivers`, `positions`, `job_runs`. |
| `analytics.py` | Consultas SQL do painel Analytics e o histórico de um motorista. |
| `cache.py` | Cache-aside no Redis usado pelo analytics. |
| `jobs.py` | Jobs `cleanup_stale_drivers` (tira do mapa quem sumiu) e `index_manual` (reindexa o manual do RAG), e o registro das execuções. |
| `cities.py` | Cidades e seus centros; `nearest_city` classifica uma posição. |
| `geo.py` | Distância haversine em metros. |
| `alembic/` | Migrations: `0001_initial.py` cria o schema; `0002_manual_chunks.py` ativa o pgvector e cria a tabela do RAG. |

### Frontend (`backend/app/static/`)

| Arquivo | O que faz |
|---|---|
| `shared/connection.js` | Abre a conexão (socket + rpc) e mostra o status "conectado a X". Usado pelas duas telas. |
| `shared/socket.js` | Cliente WebSocket: conectar, enviar e receber JSON. |
| `shared/rpc.js` | Transforma `request`/`response` em Promises (casa as mensagens pelo `id`). |
| `shared/geo.js` | Matemática geográfica pura: distância, mover N metros, filtro de movimento. |
| `shared/basemap.js` | Cria o mapa Leaflet com os tiles do OpenStreetMap. |
| `admin/js/api.js` | O socket único do admin, o `join` e as funções `api.getX()` usadas pelos painéis. |
| `admin/js/main.js` | Liga tudo: recebe o stream da frota, envia a área visível, roda o render loop. |
| `admin/js/fleet.js` | Cópia local da frota (`Map` por `driver_id`). |
| `admin/js/map.js` | Marcadores em canvas, animação entre posições e trilha do motorista clicado. |
| `admin/js/sim.js`, `analytics.js`, `jobs.js`, `chat.js` | Os painéis da barra lateral. O Chat mostra as tools que o modelo chamou e centraliza o motorista citado. |
| `driver/js/main.js` | Liga tudo no app do motorista. |
| `driver/js/join.js` | Tela de entrada: validação de lat/lon e atalho de cidade. |
| `driver/js/session.js` | Id do motorista (por aba), última posição e o `join` com o servidor. |
| `driver/js/drive.js` | Tela de direção: mapa, marcador, modos manual/auto e o laço de movimento. |
| `driver/js/controls.js` | Teclado (setas/WASD) como estado: quais teclas estão pressionadas. |
| `driver/js/autodrive.js` | Modo Auto: anda até pontos aleatórios e faz paradas. |
| `driver/js/publisher.js` | Decide quando enviar: limite de 1/s + filtro de 10 m + heartbeat. |

### Simulador (`simulator/`)

| Arquivo | O que faz |
|---|---|
| `simulator.py` | Estado da simulação, os comandos do painel (canal `sim:cmd`) e o `main`. |
| `driver.py` | Um bot: percorre a rota da cidade e envia a posição a cada tick. |
| `telemetry.py` | O WebSocket do simulador, com reconexão (backoff exponencial + jitter). |
| `cities.py` | Cidades com os pontos de início e fim de cada rota. |

## Conceitos para estudar

| Conceito | Onde |
|---|---|
| Escala horizontal / API sem estado | `docker-compose.yml`, `store.py` |
| Load balancing (`least_conn`) | `nginx/nginx.conf` |
| Pub/sub e fanout | `events.py`, `ws.py` |
| Snapshot + eventos sem perder nada | `ws.py` → `finish_sync` |
| União discriminada (validação por `type`) | `schemas.py` |
| Autorização em duas camadas, negar por padrão | `ws_handler.py` (`ALLOWED`), `rpc.py` (`@op`) |
| Pedido/resposta sobre WebSocket | `rpc.py`, `shared/rpc.js` |
| Filtro de movimento (dead-band) + heartbeat | `publisher.js`, `ingest.py` |
| Cache-aside com TTL | `cache.py` |
| Upsert e log append-only | `ingest.py`, `models.py` |
| Índice geográfico | `store.py` (`GEOADD`/`GEOSEARCH`) |
| Backoff exponencial com jitter | `simulator/telemetry.py` |
| Render loop desacoplado + interpolação + canvas | `admin/js/main.js`, `map.js` |

## Limitações conhecidas

- Não há autenticação: qualquer cliente pode entrar como `admin` ou `sim`.
- Admin e motorista não reconectam sozinhos (só o simulador reconecta). Se a conexão
  cair, recarregue a página.
- O job de limpeza só roda pelo botão "Run now" do painel Jobs.
- Chat: o modelo local (3B) tira coordenadas de lugares da própria memória e erra (ex.:
  "Paulista" vira Praça da Sé); às vezes ignora regras do prompt. Trocar `LLM_MODEL` por um
  modelo maior melhora, ao custo de RAM e velocidade.
- Chat (RAG): perguntas em 1ª pessoa ("se eu ficar sem sinal…") às vezes não acionam a busca no
  manual, e perguntas fora do escopo são respondidas mesmo assim. Avaliação atual: 12/21
  (`python -m app.ai.eval`).
- Chat: duas abas usando a mesma conversa ao mesmo tempo podem embaralhar o histórico (o
  painel envia uma pergunta por vez, mas não há lock entre abas).

A arquitetura completa (componentes, conexões, arquivos por domínio e decisões) está em `ARQUITETURA.md`.
