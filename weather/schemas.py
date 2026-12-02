"""Formatos de dados do serviço. Também viram a documentação em /docs."""
import datetime as dt

from pydantic import BaseModel


class Place(BaseModel):
    """Uma cidade já resolvida pela Geocoding API (nome -> coordenadas e fuso)."""

    name: str
    country: str
    lat: float
    lon: float
    # Nome IANA do fuso (ex.: "America/Sao_Paulo"). É passado ao provedor para que
    # `date` seja interpretado no calendário local da cidade.
    timezone: str


class WeatherResponse(BaseModel):
    """Clima de um dia numa cidade. Unidades fixas: °C, mm e m/s."""

    city: str
    country: str
    date: dt.date
    temp_min_c: float
    temp_max_c: float
    description: str
    # Chance de chuva (0 a 100). None = não se aplica (dia passado) ou o provedor não informou.
    rain_probability_pct: int | None
    # Soma da chuva do dia, em mm. None = o provedor não informou.
    precipitation_mm: float | None
    # Rajada média máxima do dia (vento a 10 m), em m/s.
    wind_max_ms: float
