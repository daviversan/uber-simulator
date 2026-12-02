"""Testes do serviço inteiro (endpoint + cache), com Open-Meteo falsa e o Redis do compose.

Rodar:  docker compose exec weather python test_service.py
Usa o banco 15 do Redis (não o 0 da aplicação) e o limpa antes de cada teste.
"""
import datetime as dt
import sys

import redis
import redis.asyncio as aredis
from fastapi.testclient import TestClient

import fake_provider as fake
import main
from settings import settings

TEST_REDIS_URL = settings.redis_url.rsplit("/", 1)[0] + "/15"
sync_r = redis.from_url(TEST_REDIS_URL, decode_responses=True)
settings.redis_url = TEST_REDIS_URL

YESTERDAY = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).date().isoformat()


def make_client() -> TestClient:
    fake.reset()
    sync_r.flushdb()
    client = TestClient(main.app)
    client.__enter__()  # roda o lifespan: cria redis e http reais...
    # ...e troca o http pelo falso (o resto do serviço não percebe).
    client.app.state.http = fake.client()
    return client


def get(client, city="London", date=YESTERDAY):
    return client.get("/weather", params={"city": city, "date": date})


def test_miss_depois_hit_sem_novo_gasto_de_cota():
    c = make_client()
    first, second = get(c), get(c)
    assert first.status_code == 200 and first.headers["x-cache"] == "MISS"
    assert second.headers["x-cache"] == "HIT" and second.json() == first.json()
    assert fake.STATE["calls"] == {"geocoding": 1, "forecast": 1}


def test_corpo_da_resposta():
    body = get(make_client()).json()
    assert body["city"] == "London" and body["description"]
    assert set(body) == {"city", "country", "date", "temp_min_c", "temp_max_c", "description",
                         "rain_probability_pct", "precipitation_mm", "wind_max_ms"}
    assert body["rain_probability_pct"] is None  # ontem: sem probabilidade


def test_nome_da_cidade_e_normalizado_no_cache():
    c = make_client()
    get(c, "London")
    assert get(c, "  LONDON ").headers["x-cache"] == "HIT"


def test_geocoding_e_reaproveitado_em_outro_dia():
    c = make_client()
    get(c, date=YESTERDAY)
    get(c, date=dt.date.today().isoformat())
    assert fake.STATE["calls"] == {"geocoding": 1, "forecast": 2}


def test_ttl_no_redis_segue_a_politica():
    c = make_client()
    get(c, date="2026-11-01")  # passado antigo
    ttl = sync_r.ttl("weather:london:2026-11-01")
    assert 29 * 86400 < ttl <= 30 * 86400, ttl
    assert 29 * 86400 < sync_r.ttl("weather:geo:london") <= 30 * 86400


def test_cidade_inexistente_404():
    r = get(make_client(), "Xyzzyville")
    assert r.status_code == 404 and "não encontrada" in r.json()["detail"]


def test_data_fora_da_janela_404_com_a_janela():
    r = get(make_client(), date="2020-01-01")
    assert r.status_code == 404 and "2026-12-12" in r.json()["detail"]


def test_timeout_do_provedor_504():
    c = make_client()
    fake.STATE["geocode_timeout"] = True
    assert get(c).status_code == 504


def test_erro_do_provedor_502():
    c = make_client()
    fake.STATE["forecast_override"] = (500, {"error": True})
    assert get(c).status_code == 502


def test_parametros_invalidos_422():
    c = make_client()
    assert c.get("/weather", params={"city": "London", "date": "ontem"}).status_code == 422
    assert c.get("/weather", params={"city": "", "date": YESTERDAY}).status_code == 422


def test_erro_nao_e_guardado_no_cache():
    c = make_client()
    fake.STATE["forecast_override"] = (500, {"error": True})
    get(c)
    fake.STATE["forecast_override"] = None
    assert get(c).headers["x-cache"] == "MISS"


def test_redis_fora_do_ar_nao_derruba_o_servico():
    c = make_client()
    c.app.state.redis = aredis.from_url("redis://localhost:1/0", decode_responses=True)  # ninguém escuta
    r = get(c)
    assert r.status_code == 200 and r.headers["x-cache"] == "MISS"


def test_cache_com_formato_antigo_e_ignorado():
    c = make_client()
    # Formato da época da OpenWeather: tem `wind_ms`, não tem `wind_max_ms`.
    sync_r.set(f"weather:london:{YESTERDAY}", '{"city":"London","wind_ms":3.0}')
    r = get(c)
    assert r.status_code == 200 and r.headers["x-cache"] == "MISS"
    assert "wind_max_ms" in r.json()


def test_health():
    assert make_client().get("/health").json() == {"status": "ok"}


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_")):
        try:
            fn()
            print(f"  ok     {name}")
        except Exception as exc:  # noqa: BLE001 - o runner mostra qualquer falha e segue
            failures += 1
            print(f"  FALHA  {name}  {type(exc).__name__}: {exc}")
    print("\nFALHAS:", failures or "nenhuma")
    sys.exit(1 if failures else 0)
