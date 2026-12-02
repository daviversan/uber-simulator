"""Testes do relatório. Rodar dentro do worker (precisa do Postgres e do Temporal do compose):

    docker compose exec report-worker python -m app.reports.test_reports

- pdf e day_bounds: funções puras.
- SQL: insere posições num dia de 2000 dentro de uma transação e desfaz no fim
  (rollback): o banco de verdade não fica com lixo.
- workflow: roda o CityReportWorkflow de verdade no servidor Temporal, mas com
  activities FALSAS numa fila só do teste. Testa a receita (ordem, retries,
  degradação), sem banco, rede ou e-mail.
"""
import asyncio
import datetime as dt
import inspect
import sys
import uuid
from datetime import timezone

from sqlalchemy import text
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.worker import Worker

from app.db import async_session
from app.reports.client import report_workflow_id
from app.reports.activities import DRIVERS_SQL, day_bounds, yesterday
from app.reports.data import CityReport, DriverRow, Report, ReportInput
from app.reports.pdf import build_pdf
from app.reports.workflows import CityReportWorkflow
from app.settings import settings

UTC = timezone.utc


# ---------- funções puras ----------

def test_day_bounds_sao_paulo_e_utc_menos_3():
    start, end = day_bounds(dt.date(2026, 11, 23), "America/Sao_Paulo")
    assert start.astimezone(UTC) == dt.datetime(2026, 11, 23, 3, tzinfo=UTC)
    assert end.astimezone(UTC) == dt.datetime(2026, 11, 24, 3, tzinfo=UTC)


def test_day_bounds_dia_de_horario_de_verao_tem_23_horas():
    # Londres adianta o relógio em 29/03/2026: o dia tem 23 h, não 24.
    start, end = day_bounds(dt.date(2026, 3, 29), "Europe/London")
    # Em UTC: subtrair dois datetimes com o mesmo tzinfo compara o relógio de parede e daria 24 h.
    assert end.astimezone(UTC) - start.astimezone(UTC) == dt.timedelta(hours=23)


def sample_report(weather: dict | None = None, note: str | None = None) -> Report:
    return Report(date="2026-11-23", timezone="America/Sao_Paulo", cities=[
        CityReport("sao_paulo", "São Paulo", [DriverRow("driver_000", 10, 1.5, "08:00", "09:00")],
                   weather, note),
        CityReport("sydney", "Sydney", [], None, "não encontrado"),
    ])


def test_pdf_gera_um_pdf():
    weather = {"description": "garoa moderada", "temp_min_c": 16.9, "temp_max_c": 22.0,
               "precipitation_mm": 4.5, "rain_probability_pct": None, "wind_max_ms": 4.2}
    pdf = build_pdf(sample_report(weather))
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000


def test_pdf_aguenta_texto_fora_do_latin1():
    report = sample_report(None, "erro com “aspas curvas” e Łódź")
    report.cities[0].city_name = "Łódź"
    assert build_pdf(report).startswith(b"%PDF")  # não levanta FPDFUnicodeEncodingException


async def test_yesterday_respeita_o_fuso():
    # 02:00 UTC do dia 24 ainda é dia 23 em São Paulo (-3 h): ontem = 22. Em Tóquio (+9 h) já é dia 24 11:00.
    assert await yesterday("2026-11-24T02:00:00+00:00", "America/Sao_Paulo") == "2026-11-22"
    assert await yesterday("2026-11-24T02:00:00+00:00", "Asia/Tokyo") == "2026-11-23"


def test_workflow_id_descreve_o_pedido():
    assert report_workflow_id("sao_paulo", "2026-11-23", None) == "report-sao_paulo-2026-11-23"
    assert report_workflow_id(None, "2026-11-23", None) == "report-todas-2026-11-23"  # mesmo formato do cli.py
    ana = report_workflow_id("london", "2026-11-23", "ana@x.com")
    assert ana == report_workflow_id("london", "2026-11-23", "ANA@x.com")             # caixa não distingue
    assert ana != report_workflow_id("london", "2026-11-23", "bia@x.com")             # destinatário distingue
    assert ana != report_workflow_id("london", "2026-11-23", None)
    assert "ana" not in ana and "@" not in ana                                        # e-mail não vaza no id


# ---------- SQL ----------

async def run_sql_with(points: list[tuple[str, float, float, dt.datetime]]) -> dict:
    """Insere `points` (driver, lat, lon, quando) e roda DRIVERS_SQL para 01/01/2000, tudo
    numa transação que é desfeita no fim."""
    async with async_session() as session:
        async with session.begin():
            for driver in {p[0] for p in points}:
                await session.execute(text("INSERT INTO drivers (driver_id) VALUES (:d) ON CONFLICT DO NOTHING"),
                                      {"d": driver})
            for driver, lat, lon, at in points:
                await session.execute(text(
                    "INSERT INTO positions (driver_id, latitude, longitude, recorded_at) VALUES (:d, :la, :lo, :at)"),
                    {"d": driver, "la": lat, "lo": lon, "at": at})
            start, end = day_bounds(dt.date(2000, 1, 1), "UTC")
            rows = (await session.execute(DRIVERS_SQL, {"start": start, "end": end})).all()
            await session.rollback()
    return {r.driver_id: r for r in rows}


def at(minute: int, second: int = 0) -> dt.datetime:
    return dt.datetime(2000, 1, 1, 10, minute, second, tzinfo=UTC)


async def test_sql_primeira_posicao_nao_vira_meia_volta_na_terra():
    # Regressão: LEAST(1, NULL) = 1 no Postgres fazia a 1ª posição valer 20.015 km.
    rows = await run_sql_with([("test_a", 0.0, 0.0, at(0))])
    assert rows["test_a"].points == 1 and rows["test_a"].meters == 0


async def test_sql_soma_os_trechos():
    # 0,001° de latitude ≈ 111,2 m. Três posições = dois trechos.
    rows = await run_sql_with([("test_a", 0.0, 0.0, at(0, 0)), ("test_a", 0.001, 0.0, at(0, 10)),
                               ("test_a", 0.002, 0.0, at(0, 20))])
    assert 222 < rows["test_a"].meters < 223, rows["test_a"].meters


async def test_sql_lacuna_maior_que_stale_after_nao_conta():
    gap_min = int(settings.stale_after_s // 60) + 1
    rows = await run_sql_with([("test_a", 0.0, 0.0, at(0)), ("test_a", 0.001, 0.0, at(0, 10)),
                               ("test_a", 5.0, 5.0, at(gap_min, 10))])  # sumiu e reapareceu longe
    assert 111 < rows["test_a"].meters < 112 and rows["test_a"].points == 3


async def test_sql_motoristas_nao_se_misturam():
    # LAG com PARTITION BY driver_id: o trecho nunca liga a posição de um motorista à de outro.
    rows = await run_sql_with([("test_a", 0.0, 0.0, at(0)), ("test_b", 10.0, 10.0, at(0, 5))])
    assert rows["test_a"].meters == 0 and rows["test_b"].meters == 0


# ---------- workflow com activities falsas ----------

CALLS: dict[str, int] = {}


@activity.defn(name="fetch_drivers")
async def fake_fetch_drivers(day: str, tz: str, city_ids: list[str]) -> dict[str, list[DriverRow]]:
    return {c: [DriverRow(f"{c}_driver", 5, 2.0, "10:00", "11:00")] for c in city_ids}


@activity.defn(name="fetch_weather")
async def fake_fetch_weather(city_name: str, day: str) -> dict:
    CALLS[city_name] = CALLS.get(city_name, 0) + 1
    if city_name == "Sydney":
        raise ApplicationError("sem dados", type="WeatherNotFound", non_retryable=True)
    if city_name == "London" and activity.info().attempt == 1:
        raise RuntimeError("weather fora do ar")  # comum = repetível: a 2ª tentativa funciona
    return {"description": "nublado", "temp_min_c": 1, "temp_max_c": 2, "wind_max_ms": 3}


@activity.defn(name="render_pdf")
async def fake_render_pdf(report: Report) -> str:
    CALLS["report"] = report
    return "/tmp/fake.pdf"


@activity.defn(name="send_email")
async def fake_send_email(pdf_path: str, subject: str, to: str | None) -> str:
    return f"falso: {subject}"


async def run_workflow(request: ReportInput):
    client = await Client.connect(settings.temporal_address)
    queue = f"test-{uuid.uuid4()}"  # fila só deste teste: o worker real não pega estas tarefas
    async with Worker(client, task_queue=queue, workflows=[CityReportWorkflow],
                      activities=[yesterday, fake_fetch_drivers, fake_fetch_weather, fake_render_pdf, fake_send_email]):
        return await client.execute_workflow(CityReportWorkflow.run, request, id=f"test-{uuid.uuid4()}",
                                             task_queue=queue)


async def test_workflow_clima_faltando_nao_derruba_o_relatorio():
    CALLS.clear()
    result = await run_workflow(ReportInput(city_ids=["sydney", "london"], date="2026-11-23"))
    assert result.driver_counts == {"sydney": 1, "london": 1}
    cities = {c.city_id: c for c in CALLS["report"].cities}
    assert cities["sydney"].weather is None and cities["sydney"].weather_note == "não encontrado"
    assert CALLS["Sydney"] == 1                       # não repetível: 1 tentativa só
    assert CALLS["London"] == 2 and cities["london"].weather["description"] == "nublado"  # repetiu e conseguiu
    assert result.email == "falso: Relatório de motoristas - 2026-11-23"


async def test_workflow_sem_data_usa_ontem_no_fuso():
    result = await run_workflow(ReportInput(city_ids=["tokyo"], timezone="Asia/Tokyo"))
    yesterday = (dt.datetime.now(UTC).astimezone(dt.timezone(dt.timedelta(hours=9))) - dt.timedelta(days=1)).date()
    assert result.date == yesterday.isoformat(), result.date


async def test_workflow_cidade_desconhecida_falha_sem_retry():
    try:
        await run_workflow(ReportInput(city_ids=["atlantida"], date="2026-11-23"))
    except WorkflowFailureError as exc:
        assert "atlantida" in str(exc.cause)
        return
    raise AssertionError("esperava WorkflowFailureError")


async def main() -> int:
    failures = 0
    for name, fn in sorted((n, f) for n, f in globals().items() if n.startswith("test_")):
        try:
            await fn() if inspect.iscoroutinefunction(fn) else fn()
            print(f"  ok     {name}")
        except Exception as exc:  # noqa: BLE001 - o runner mostra qualquer falha e segue
            failures += 1
            print(f"  FALHA  {name}  {type(exc).__name__}: {exc}")
    print("\nFALHAS:", failures or "nenhuma")
    return failures


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
