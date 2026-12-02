"""Serviço de clima: devolve as condições de uma cidade em um dia.

    GET /weather?city=London&date=2026-11-15

Único serviço que fala com o provedor de clima (Open-Meteo). O resto do sistema
(o worker de relatórios, no 4b) pergunta aqui e nunca fala com o provedor.

Códigos de resposta:
    200  ok (cabeçalho X-Cache: HIT ou MISS)
    404  cidade desconhecida, ou sem dados para o dia (não adianta tentar de novo)
    422  parâmetros inválidos (ex.: data mal formatada)
    502  o provedor respondeu erro
    504  o provedor demorou demais
"""
import datetime as dt
import logging
from contextlib import asynccontextmanager

import httpx
import redis.asyncio as redis
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse

import cache
import openmeteo
from errors import UpstreamError, WeatherError
from schemas import WeatherResponse
from settings import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = redis.from_url(settings.redis_url, decode_responses=True)
    # Um cliente para o processo inteiro: reaproveita conexões (pool) em vez de
    # abrir uma conexão TLS nova a cada requisição. Sem base_url: o provedor tem
    # dois hosts (geocoding e forecast), então cada chamada leva a URL completa.
    app.state.http = httpx.AsyncClient(timeout=settings.http_timeout_s)
    yield
    await app.state.http.aclose()
    await app.state.redis.aclose()


app = FastAPI(title="Weather", lifespan=lifespan)


@app.exception_handler(WeatherError)
async def weather_error_handler(request: Request, exc: WeatherError) -> JSONResponse:
    if isinstance(exc, UpstreamError):
        status = 504 if exc.timeout else 502
    else:  # CityNotFound, NoDataForDate
        status = 404
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/weather", response_model=WeatherResponse)
async def get_weather(
    request: Request,
    response: Response,
    city: str = Query(min_length=1, max_length=80),
    date: dt.date = Query(description="Dia no calendário local da cidade (YYYY-MM-DD)"),
) -> WeatherResponse:
    r, http = request.app.state.redis, request.app.state.http

    # Cache-aside: olha no cache; se não achar, busca no provedor e guarda.
    cached = await cache.get_weather(r, city, date)
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached

    # Coordenadas de uma cidade não mudam: guarda por muito tempo e poupa a
    # chamada de geocodificação em todo dia novo da mesma cidade.
    place = await cache.get_place(r, city)
    if place is None:
        place = await openmeteo.geocode(http, city)
        await cache.set_place(r, city, place)

    values, utc_offset_s = await openmeteo.fetch_day(http, place, date)
    result = openmeteo.summarize(place, date, values, utc_offset_s)
    await cache.set_weather(r, city, date, result, utc_offset_s)

    response.headers["X-Cache"] = "MISS"
    return result
