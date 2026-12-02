"""Testes do cliente da Open-Meteo, contra o provedor falso (sem rede, sem Redis).

Rodar:   docker compose exec weather python test_openmeteo.py
Real:    docker compose exec weather python test_openmeteo.py --live
         (consulta a Open-Meteo de verdade para as 6 cidades do projeto)
"""
import asyncio
import datetime as dt
import inspect
import sys

import fake_provider as fake
from errors import CityNotFound, NoDataForDate, UpstreamError
from openmeteo import fetch_day, geocode, summarize
from schemas import Place
from wmo import describe_weather_code

DAY = dt.date(2026, 11, 26)
LONDON = Place(name="London", country="Reino Unido", lat=51.5, lon=-0.12, timezone="Europe/London")
VALUES = {"weather_code": 61, "temperature_2m_min": 11.2, "temperature_2m_max": 18.9,
          "precipitation_sum": 4.3, "precipitation_probability_max": 80, "wind_speed_10m_max": 6.1}
NOW = dt.datetime(2026, 11, 27, 12, 0, tzinfo=dt.timezone.utc)


def raises(exc_type, coro_fn):
    """Roda uma corrotina que deve levantar `exc_type`; devolve a exceção."""
    try:
        asyncio.run(coro_fn())
    except exc_type as exc:
        return exc
    raise AssertionError(f"esperava {exc_type.__name__}")


async def test_geocode_ok():
    fake.reset()
    place = await geocode(fake.client(), "London")
    assert (place.name, place.timezone, place.lat) == ("London", "Europe/London", 51.5)


def test_geocode_sem_resultado_e_cidade_inexistente():
    fake.reset()
    raises(CityNotFound, lambda: geocode(fake.client(), "Xyzzyville"))


def test_geocode_timeout_marca_timeout():
    fake.reset()
    fake.STATE["geocode_timeout"] = True
    assert raises(UpstreamError, lambda: geocode(fake.client(), "London")).timeout is True


async def test_fetch_day_ok():
    fake.reset()
    values, offset = await fetch_day(fake.client(), LONDON, DAY)
    assert values["temperature_2m_max"] == 18.9 and offset == 0
    assert "time" not in values


def test_fora_da_janela_vira_nodata_com_a_janela_na_mensagem():
    fake.reset()
    exc = raises(NoDataForDate, lambda: fetch_day(fake.client(), LONDON, dt.date(2020, 1, 1)))
    assert "2026-08-26" in str(exc) and "2026-12-12" in str(exc)


def test_outro_400_e_bug_nosso_nao_nodata():
    fake.reset()
    fake.STATE["forecast_override"] = (400, {"error": True, "reason": "Data corrupted at path ''"})
    raises(UpstreamError, lambda: fetch_day(fake.client(), LONDON, DAY))


def test_429_limite_de_uso_vira_upstream():
    fake.reset()
    fake.STATE["forecast_override"] = (429, {"error": True, "reason": "Daily API request limit exceeded"})
    exc = raises(UpstreamError, lambda: fetch_day(fake.client(), LONDON, DAY))
    assert exc.timeout is False and "429" in str(exc)


def test_resposta_de_outro_dia_e_recusada():
    fake.reset()
    fake.STATE["forecast_override"] = (200, {"utc_offset_seconds": 0, "daily": {
        "time": ["2026-11-01"], **{k: [v] for k, v in VALUES.items()}}})
    raises(UpstreamError, lambda: fetch_day(fake.client(), LONDON, DAY))


def test_resposta_sem_daily_e_recusada():
    fake.reset()
    fake.STATE["forecast_override"] = (200, {"utc_offset_seconds": 0})
    raises(UpstreamError, lambda: fetch_day(fake.client(), LONDON, DAY))


def test_summarize_dia_passado_nao_tem_probabilidade():
    out = summarize(LONDON, DAY, VALUES, 0, now=NOW)  # DAY = ontem
    assert out.rain_probability_pct is None
    assert (out.temp_min_c, out.temp_max_c, out.precipitation_mm, out.wind_max_ms) == (11.2, 18.9, 4.3, 6.1)


def test_summarize_hoje_e_futuro_tem_probabilidade():
    assert summarize(LONDON, dt.date(2026, 11, 27), VALUES, 0, now=NOW).rain_probability_pct == 80
    assert summarize(LONDON, dt.date(2026, 11, 28), VALUES, 0, now=NOW).rain_probability_pct == 80


def test_summarize_usa_o_calendario_local():
    # 23:30 UTC do dia 27 já é dia 28 em Tóquio (+9h): o dia 27 lá é "ontem".
    late = dt.datetime(2026, 11, 27, 23, 30, tzinfo=dt.timezone.utc)
    assert summarize(LONDON, dt.date(2026, 11, 27), VALUES, 32400, now=late).rain_probability_pct is None
    assert summarize(LONDON, dt.date(2026, 11, 27), VALUES, 0, now=late).rain_probability_pct == 80


def test_summarize_campos_opcionais_ausentes():
    values = {k: v for k, v in VALUES.items() if k not in ("precipitation_sum", "precipitation_probability_max")}
    out = summarize(LONDON, dt.date(2026, 11, 28), values, 0, now=NOW)
    assert out.precipitation_mm is None and out.rain_probability_pct is None


def test_summarize_temperatura_nula_e_upstream():
    try:
        summarize(LONDON, DAY, {**VALUES, "temperature_2m_max": None}, 0, now=NOW)
    except UpstreamError:
        return
    raise AssertionError("esperava UpstreamError")


def test_wmo_todos_os_codigos_documentados_tem_texto_proprio():
    # Sem isto o teste abaixo passaria com a tabela vazia (tudo cairia no texto genérico).
    official = [0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
                80, 81, 82, 85, 86, 95, 96, 99]
    generic = describe_weather_code(None)
    missing = [c for c in official if describe_weather_code(c) == generic]
    assert not missing, f"códigos sem descrição: {missing}"
    assert describe_weather_code(63) == "chuva moderada"


def test_wmo_sempre_devolve_texto_nao_vazio():
    for code in (0, 3, 45, 61, 65, 80, 95, 99, None, 1234):
        text = describe_weather_code(code)
        assert isinstance(text, str) and text.strip(), code


async def live() -> None:
    """Consulta a Open-Meteo de verdade: geocoding + ontem + hoje + amanhã para cada cidade."""
    import httpx

    cities = ["Sao Paulo", "Rio de Janeiro", "London", "New York", "Tokyo", "Lagos"]
    today = dt.datetime.now(dt.timezone.utc).date()
    async with httpx.AsyncClient(timeout=10) as client:
        for city in cities:
            place = await geocode(client, city)
            print(f"  {city:15} -> {place.name}, {place.country} ({place.timezone})")
            for day in (today - dt.timedelta(days=1), today, today + dt.timedelta(days=1)):
                values, offset = await fetch_day(client, place, day)
                w = summarize(place, day, values, offset)
                print(f"      {day}  {w.temp_min_c:5.1f}..{w.temp_max_c:5.1f} °C  "
                      f"chuva {w.precipitation_mm} mm  prob {w.rain_probability_pct}  "
                      f"vento {w.wind_max_ms} m/s  {w.description}")
        try:
            await fetch_day(client, place, dt.date(2020, 1, 1))
        except NoDataForDate as exc:
            print(f"  data antiga -> 404 como esperado: {exc}")
    print("\nLIVE ok")


if __name__ == "__main__":
    if "--live" in sys.argv:
        asyncio.run(live())
        sys.exit(0)
    failures = 0
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_")):
        try:
            asyncio.run(fn()) if inspect.iscoroutinefunction(fn) else fn()
            print(f"  ok     {name}")
        except Exception as exc:  # noqa: BLE001 - o runner mostra qualquer falha e segue
            failures += 1
            print(f"  FALHA  {name}  {type(exc).__name__}: {exc}")
    print("\nFALHAS:", failures or "nenhuma")
    sys.exit(1 if failures else 0)
