"""Activities: o trabalho com efeito colateral do relatório.

Uma activity é uma função comum que o Temporal chama, cronometra e, se falhar, chama
de novo (retry), segundo as regras definidas no workflow. Por isso cada uma:
- faz UMA coisa (se o e-mail falhar, só o e-mail é repetido, não a consulta ao banco);
- deve ser segura para repetir (idempotente), ou pelo menos aceitar repetir;
- diz quando NÃO adianta repetir: ApplicationError(non_retryable=True).

As assíncronas (banco, HTTP) rodam no event loop do worker. As síncronas (PDF,
smtplib) bloqueiam, então rodam numa thread (activity_executor em worker.py).
"""
import datetime as dt
import smtplib
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text
from temporalio import activity
from temporalio.exceptions import ApplicationError

from app.cities import CITIES, nearest_city
from app.db import async_session
from app.geo import EARTH_RADIUS_M
from app.reports.data import DriverRow, Report
from app.reports.pdf import build_pdf
from app.settings import settings

# Toda a conta pesada fica no Postgres: um dia tem ~200 mil posições, e trazer tudo
# para o Python só para somar seria lento e gastaria memória. O banco devolve uma
# linha por motorista.
#   LAG(...) OVER w  = valor da linha anterior do MESMO motorista (função de janela);
#   a distância de cada trecho é a mesma fórmula de haversine de app/geo.py.
# Um trecho só conta se as duas posições estão a no máximo stale_after_s uma da
# outra. Mais que isso, o motorista ficou sem sinal (e saiu do mapa): não sabemos
# por onde ele andou, então o salto até onde reapareceu não é percurso.
# As constantes entram no texto (vêm do nosso código, não do usuário); só as datas
# são parâmetros.
DRIVERS_SQL = text(f"""
WITH ordered AS (
    SELECT driver_id, latitude, longitude, recorded_at,
           LAG(latitude)    OVER w AS prev_lat,
           LAG(longitude)   OVER w AS prev_lon,
           LAG(recorded_at) OVER w AS prev_at
    FROM positions
    WHERE recorded_at >= :start AND recorded_at < :end
    WINDOW w AS (PARTITION BY driver_id ORDER BY recorded_at)
),
segments AS (
    SELECT *,
           -- O CASE deixa NULL os trechos que não contam, e o SUM ignora NULL.
           -- A 1ª posição de cada motorista (prev_at NULL) TEM de cair aqui: no
           -- Postgres LEAST(1, NULL) devolve 1 (ignora o NULL), e a fórmula daria
           -- ASIN(1) = meia volta na Terra, 20.015 km.
           CASE WHEN prev_at IS NOT NULL
                 AND recorded_at - prev_at <= INTERVAL '{settings.stale_after_s} seconds'
           THEN 2 * {EARTH_RADIUS_M} * ASIN(LEAST(1, SQRT(
                    POWER(SIN(RADIANS(latitude - prev_lat) / 2), 2)
                    + COS(RADIANS(prev_lat)) * COS(RADIANS(latitude))
                      * POWER(SIN(RADIANS(longitude - prev_lon) / 2), 2)
                )))
           END AS meters
    FROM ordered
)
SELECT driver_id,
       AVG(latitude)    AS avg_lat,
       AVG(longitude)   AS avg_lon,
       COUNT(*)         AS points,
       MIN(recorded_at) AS first_seen,
       MAX(recorded_at) AS last_seen,
       COALESCE(SUM(meters), 0) AS meters
FROM segments
GROUP BY driver_id
""")



def day_bounds(day: dt.date, tz: str) -> tuple[dt.datetime, dt.datetime]:
    """Início (incluído) e fim (excluído) de `day` no fuso `tz`.

    Com o fuso de verdade (zoneinfo), não um deslocamento fixo: em dia de mudança de
    horário de verão o dia tem 23 ou 25 horas, e a conta continua certa.
    """
    zone = ZoneInfo(tz)
    start = dt.datetime.combine(day, dt.time.min, tzinfo=zone)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=zone)
    return start, end


@activity.defn
async def yesterday(now_iso: str, tz: str) -> str:
    """Ontem no fuso `tz`, a partir do instante `now_iso` (o workflow.now() do workflow).

    Existe como activity só porque o sandbox do workflow não deixa usar zoneinfo
    (o ZoneInfo vira um proxy que o datetime recusa). Continua determinístico: o
    instante vem de fora, e o mesmo instante dá sempre o mesmo dia. Local activity:
    roda no próprio worker, sem ida ao servidor, para algo que leva microssegundos.
    `async` porque não bloqueia: dispensa a thread que as activities síncronas pedem.
    """
    now = dt.datetime.fromisoformat(now_iso).astimezone(ZoneInfo(tz))
    return str((now - dt.timedelta(days=1)).date())


@activity.defn
async def fetch_drivers(day: str, tz: str, city_ids: list[str]) -> dict[str, list[DriverRow]]:
    """Motoristas de cada cidade no dia: posições, km, primeiro e último sinal.

    Não há coluna "cidade": como em analytics.by_city, a cidade é a mais próxima da
    posição média do motorista no dia. Só leitura, então repetir é seguro.
    """
    start, end = day_bounds(dt.date.fromisoformat(day), tz)
    async with async_session() as session:
        rows = (await session.execute(DRIVERS_SQL, {"start": start, "end": end})).all()

    zone = ZoneInfo(tz)
    by_city: dict[str, list[DriverRow]] = {city_id: [] for city_id in city_ids}
    for row in rows:
        city_id = nearest_city(row.avg_lat, row.avg_lon)
        if city_id in by_city:
            by_city[city_id].append(DriverRow(
                driver_id=row.driver_id,
                points=row.points,
                km=round(float(row.meters) / 1000, 1),
                first_seen=row.first_seen.astimezone(zone).strftime("%H:%M"),
                last_seen=row.last_seen.astimezone(zone).strftime("%H:%M"),
            ))
    for drivers in by_city.values():
        drivers.sort(key=lambda d: d.km, reverse=True)
    activity.logger.info("%s: %d motoristas no total", day, len(rows))
    return by_city


@activity.defn
async def fetch_weather(city_name: str, day: str) -> dict:
    """Clima da cidade no dia, pelo serviço weather.

    O serviço weather já fala a língua dos retries: 404 = não adianta repetir
    (cidade ou dia sem dados), 502/504 = o provedor falhou, vale tentar de novo.
    """
    try:
        async with httpx.AsyncClient(base_url=settings.weather_url, timeout=15) as client:
            response = await client.get("/weather", params={"city": city_name, "date": day})
    except httpx.HTTPError as exc:
        # weather fora do ar, DNS, timeout: exceção comum = o Temporal repete.
        raise RuntimeError(f"serviço weather inacessível: {exc!r}") from exc

    detail = response.text[:200]
    if response.status_code == 200:
        return response.json()
    # Repetir NÃO conserta: cidade/dia sem dados (404) ou pedido mal formado (422, bug nosso).
    # O `type` é como o workflow reconhece o erro: só o 404 vira "não encontrado" no PDF.
    if response.status_code == 404:
        raise ApplicationError(f"sem clima para {city_name} em {day}: {detail}",
                               type="WeatherNotFound", non_retryable=True)
    if response.status_code == 422:
        raise ApplicationError(f"pedido de clima inválido para {city_name} em {day}: {detail}",
                               type="WeatherBadRequest", non_retryable=True)
    # Todo o resto (502, 504 e códigos inesperados) pode passar sozinho: exceção comum = o Temporal repete.
    raise RuntimeError(f"serviço weather respondeu {response.status_code}: {detail}")


@activity.defn
def render_pdf(report: Report) -> str:
    """Grava o PDF em reports_dir e devolve o caminho.

    Devolve o caminho, não os bytes: o que uma activity devolve fica guardado no
    histórico do Temporal, que tem limite de tamanho (2 MB por valor) e não é um
    lugar para arquivos. É o padrão "claim check": guarda o volume fora, passa o
    tíquete adiante. Funciona porque o único worker enxerga o mesmo disco; com
    vários workers em máquinas diferentes, o arquivo iria para um storage
    compartilhado (ex.: S3).
    """
    cities = "-".join(city.city_id for city in report.cities) if len(report.cities) < len(CITIES) else "todas"
    path = Path(settings.reports_dir) / f"relatorio-{report.date}-{cities}.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Mesmo nome a cada tentativa: repetir sobrescreve o arquivo, não cria outro (idempotente).
    path.write_bytes(build_pdf(report))
    return str(path)


@activity.defn
def send_email(pdf_path: str, subject: str, to: str | None) -> str:
    """Envia o PDF por e-mail (Gmail SMTP). Devolve o que aconteceu, em texto.

    Atenção: e-mail NÃO é idempotente. Se o Gmail aceitar a mensagem e a conexão cair
    antes da confirmação, o Temporal repete e chega um e-mail duplicado. É o
    "at-least-once" (pelo menos uma vez): para um relatório, duplicar é melhor que perder.
    """
    to = to or settings.report_email_to
    if not settings.smtp_user or not to:
        return "pulado: SMTP_USER ou REPORT_EMAIL_TO não configurado"

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_user
    message["To"] = to
    message.set_content(f"{subject}\n\nO relatório segue em anexo (PDF).")
    path = Path(pdf_path)
    message.add_attachment(path.read_bytes(), maintype="application", subtype="pdf", filename=path.name)

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
            smtp.starttls()  # a partir daqui a conexão é criptografada: só então manda a senha
            smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        # Senha errada não melhora com o tempo: parar já, com a dica do conserto.
        raise ApplicationError(
            f"Gmail recusou o login ({exc.smtp_code}). Use uma senha de app, não a senha da conta.",
            type="SmtpAuth", non_retryable=True,
        ) from None
    # Qualquer outro erro (rede, servidor ocupado) sobe como está: o Temporal repete.
    return f"enviado para {to}"
