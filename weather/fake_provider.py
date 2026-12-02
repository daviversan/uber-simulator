"""Open-Meteo falsa para os testes: um handler para o httpx.MockTransport.

Responde aos dois hosts do provedor (geocoding e forecast) com o MESMO formato
da API real, conferido contra respostas reais. Cada teste ajusta o comportamento
mudando STATE antes de chamar.
"""
import datetime as dt

import httpx

# nome (minúsculo) -> (name, country, lat, lon, timezone, utc_offset_s)
CITIES = {
    "london": ("London", "Reino Unido", 51.5, -0.12, "Europe/London", 0),
    "são paulo": ("São Paulo", "Brasil", -23.55, -46.63, "America/Sao_Paulo", -10800),
    "tokyo": ("Tokyo", "Japão", 35.69, 139.69, "Asia/Tokyo", 32400),
}
WINDOW_START, WINDOW_END = dt.date(2026, 8, 26), dt.date(2026, 12, 12)

STATE: dict = {}


def reset() -> None:
    """Volta ao comportamento normal. `calls` conta requisições por tipo."""
    STATE.clear()
    STATE.update(calls={"geocoding": 0, "forecast": 0}, forecast_override=None, geocode_timeout=False)


reset()


def handler(request: httpx.Request) -> httpx.Response:
    params = request.url.params
    if request.url.host.startswith("geocoding"):
        STATE["calls"]["geocoding"] += 1
        if STATE["geocode_timeout"]:
            raise httpx.ReadTimeout("simulado", request=request)
        city = CITIES.get(params["name"].strip().casefold())
        if city is None:
            return httpx.Response(200, json={"generationtime_ms": 0.4})  # sem a chave `results`
        name, country, lat, lon, tz, _ = city
        return httpx.Response(200, json={"results": [
            {"name": name, "country": country, "latitude": lat, "longitude": lon, "timezone": tz}]})

    STATE["calls"]["forecast"] += 1
    if STATE["forecast_override"] is not None:
        status, body = STATE["forecast_override"]
        return httpx.Response(status, json=body)
    day = dt.date.fromisoformat(params["start_date"])
    if not WINDOW_START <= day <= WINDOW_END:
        return httpx.Response(400, json={"error": True, "reason": (
            f"Parameter 'start_date' is out of allowed range from {WINDOW_START} to {WINDOW_END}")})
    offset = next(c[5] for c in CITIES.values() if c[2] == float(params["latitude"]))
    return httpx.Response(200, json={"utc_offset_seconds": offset, "daily": {
        "time": [day.isoformat()], "weather_code": [61], "temperature_2m_min": [11.2],
        "temperature_2m_max": [18.9], "precipitation_sum": [4.3],
        "precipitation_probability_max": [80], "wind_speed_10m_max": [6.1]}})


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))
