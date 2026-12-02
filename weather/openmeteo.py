"""Cliente da Open-Meteo (https://open-meteo.com): do nome da cidade ao clima de um dia.

    nome da cidade ──▶ Geocoding API ──▶ lat/lon + fuso ──▶ Forecast API ──▶ valores do dia

Gratuita para uso não comercial, sem chave e sem cadastro (limite: 10.000
chamadas/dia). As falhas viram exceções de errors.py; quem chama este módulo
nunca vê httpx.
"""
import datetime as dt
import logging
from typing import Any

import httpx

from errors import CityNotFound, NoDataForDate, UpstreamError
from schemas import Place, WeatherResponse
from settings import settings
from wmo import describe_weather_code

logger = logging.getLogger(__name__)

# Variáveis diárias pedidas. Cada uma vira um campo de WeatherResponse (ver summarize).
DAILY = ",".join([
    "weather_code",
    "temperature_2m_min",
    "temperature_2m_max",
    "precipitation_sum",
    "precipitation_probability_max",
    "wind_speed_10m_max",
])


def _reason(response: httpx.Response) -> str:
    """Motivo que a Open-Meteo dá nos erros 400: {"error": true, "reason": "..."}."""
    try:
        return str(response.json().get("reason", ""))
    except (ValueError, AttributeError):
        return response.text[:200]


async def _get(client: httpx.AsyncClient, url: str, params: dict[str, Any]) -> Any:
    """GET no provedor. Devolve o JSON de uma resposta 200; o resto vira exceção."""
    try:
        response = await client.get(url, params=params)
    except httpx.TimeoutException as exc:
        logger.error("timeout chamando %s: %r", url, exc)
        raise UpstreamError("o provedor de clima demorou demais", timeout=True) from exc
    except httpx.HTTPError as exc:
        logger.error("falha de rede chamando %s: %r", url, exc)
        raise UpstreamError("falha de rede ao falar com o provedor de clima") from exc

    if response.status_code == 200:
        try:
            return response.json()
        except ValueError:
            raise UpstreamError("resposta inválida do provedor de clima") from None

    if response.status_code == 400:
        reason = _reason(response)
        # Data fora da janela que o provedor cobre. É o pedido que não tem resposta,
        # não uma falha do provedor, e a mensagem já informa a janela real.
        if "out of allowed range" in reason:
            raise NoDataForDate(f"o provedor não tem dados para essa data ({reason})")
        # Qualquer outro 400 é um bug NOSSO (parâmetro errado): vai para o log.
        logger.error("Open-Meteo recusou a requisição (400): %s", reason)
        raise UpstreamError("o provedor de clima recusou a requisição")

    logger.error("Open-Meteo respondeu %s em %s", response.status_code, url)  # ex.: 429 = limite de uso
    raise UpstreamError(f"o provedor de clima respondeu {response.status_code}")


async def geocode(client: httpx.AsyncClient, city: str) -> Place:
    """Nome da cidade -> coordenadas e fuso.

    `count=1` confia na ordem do provedor, que prioriza as cidades mais populosas.
    Conferido com as 6 cidades do projeto (incluindo Lagos, que também existe em
    Portugal): todas vieram certas.
    """
    data = await _get(client, f"{settings.openmeteo_geocoding_url}/v1/search",
                      {"name": city, "count": 1, "language": "pt"})
    # Sem resultado, a Open-Meteo responde 200 SEM a chave `results` (não é 404).
    results = data.get("results") if isinstance(data, dict) else None
    if not results:
        raise CityNotFound(f"cidade não encontrada: {city}")
    try:
        hit = results[0]
        return Place(
            name=hit["name"],
            country=hit.get("country", ""),
            lat=hit["latitude"],
            lon=hit["longitude"],
            timezone=hit.get("timezone", "auto"),
        )
    except (KeyError, TypeError, ValueError):
        raise UpstreamError("resposta inesperada da Geocoding API") from None


async def fetch_day(client: httpx.AsyncClient, place: Place, day: dt.date) -> tuple[dict[str, Any], int]:
    """Os valores diários de `day` e o deslocamento do fuso da cidade, em segundos.

    `day` é um dia do calendário LOCAL da cidade: passamos o fuso dela ao provedor,
    que já devolve o dia nesse calendário. O deslocamento volta junto porque o cache
    precisa dele para saber o que é "hoje" na cidade.
    """
    data = await _get(client, f"{settings.openmeteo_forecast_url}/v1/forecast", {
        "latitude": place.lat,
        "longitude": place.lon,
        "daily": DAILY,
        "wind_speed_unit": "ms",
        "timezone": place.timezone,
        "start_date": day.isoformat(),
        "end_date": day.isoformat(),
    })
    try:
        daily = data["daily"]
        if daily["time"] != [day.isoformat()]:
            raise UpstreamError("o provedor respondeu para outro dia")
        values = {name: series[0] for name, series in daily.items() if name != "time"}
        return values, int(data["utc_offset_seconds"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise UpstreamError("resposta inesperada do provedor de clima") from None


def summarize(
    place: Place, day: dt.date, values: dict[str, Any], utc_offset_s: int, now: dt.datetime | None = None
) -> WeatherResponse:
    """Valores do provedor -> o nosso formato enxuto e estável.

    O provedor pode mudar ou omitir campos; este é o único lugar que precisa saber
    disso. O resto do sistema só conhece WeatherResponse. `now` existe para testes.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    local_today = (now + dt.timedelta(seconds=utc_offset_s)).date()
    probability = values.get("precipitation_probability_max")
    try:
        return WeatherResponse(
            city=place.name,
            country=place.country,
            date=day,
            temp_min_c=values["temperature_2m_min"],
            temp_max_c=values["temperature_2m_max"],
            description=describe_weather_code(values.get("weather_code")),
            # A Open-Meteo também devolve "probabilidade" para dias passados (77% para um
            # dia de 40 dias atrás), o que não faz sentido: só vale para o que ainda vai acontecer.
            rain_probability_pct=None if day < local_today or probability is None else round(probability),
            precipitation_mm=values.get("precipitation_sum"),
            wind_max_ms=values["wind_speed_10m_max"],
        )
    except (KeyError, TypeError, ValueError):  # ValueError inclui o ValidationError do pydantic
        raise UpstreamError("resposta inesperada do provedor de clima") from None
