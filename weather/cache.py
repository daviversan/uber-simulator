"""Cache das respostas no Redis (cache-aside: quem chama procura, e se não achar busca e guarda).

Duas coisas são guardadas:
    weather:{cidade}:{dia}  o resumo do clima, com TTL que depende do dia (ver cache_ttl_seconds)
    weather:geo:{cidade}    as coordenadas da cidade, por muito tempo

O cache é uma otimização, não uma dependência: se o Redis cair, o serviço
continua respondendo (só gasta mais cota do provedor). Por isso toda função
aqui engole erros do Redis e registra um aviso.
"""
import datetime as dt
import logging

import redis.asyncio as redis
from pydantic import ValidationError

from schemas import Place, WeatherResponse

logger = logging.getLogger(__name__)

# Coordenadas de uma cidade não mudam.
GEO_TTL_S = 30 * 24 * 3600


def cache_ttl_seconds(day: dt.date, now: dt.datetime) -> int:
    """Por quantos segundos guardar o clima de `day`, sabendo que agora é `now`.

    `now` está no horário LOCAL da cidade (datetime com o fuso dela), porque
    `day` é um dia do calendário local. Passado, hoje e futuro têm naturezas
    diferentes, e o TTL é a política que decide quanto tempo cada uma vale.
    """
    hour = 3600
    day_s = 24 * hour
    today = now.date()
    yesterday = today - dt.timedelta(days=1)

    # A conta que sustenta os números: a cota é de 10.000 chamadas/dia e o relatório
    # diário usa ~12 (geocoding + forecast por cidade). TTL curto em previsão quase
    # não custa cota, então o que limita o TTL é quão velha uma previsão pode estar,
    # não a economia de chamadas.
    if day < yesterday:
        # Passado: o dia está fechado e o dado não muda mais. Guardar custa só
        # algumas centenas de bytes por entrada, então o prazo pode ser longo.
        return 30 * day_s
    if day == yesterday:
        # Ontem: o relatório da meia-noite pede o dia que fechou há segundos, e
        # NÃO sabemos se o provedor já tem o dado final. Prazo curto limita o
        # estrago de ter guardado um dado incompleto. PROVISÓRIO: conferir com a
        # chave real (às 00:05 e às 06:00) e, se o dado não mudar, tratar como o resto do passado.
        return 3 * hour
    if day == today:
        # Hoje: previsão atualizada várias vezes ao dia, mas NUNCA além da
        # meia-noite local (senão a previsão da manhã sobreviveria até o relatório
        # do dia seguinte). O limite é a meia-noite da CIDADE, não a UTC.
        midnight = dt.datetime.combine(today + dt.timedelta(days=1), dt.time.min, tzinfo=now.tzinfo)
        seconds_left = int((midnight - now).total_seconds())
        return max(1, min(hour, seconds_left))  # o Redis recusa TTL <= 0
    return 6 * hour        # futuro: previsão que muda mais devagar que a de hoje


def _key(city: str, day: dt.date) -> str:
    # Normaliza: "London", " london " e "LONDON" são a mesma entrada.
    return f"weather:{city.strip().casefold()}:{day.isoformat()}"


def _geo_key(city: str) -> str:
    return f"weather:geo:{city.strip().casefold()}"


async def get_weather(r: redis.Redis, city: str, day: dt.date) -> WeatherResponse | None:
    try:
        raw = await r.get(_key(city, day))
    except redis.RedisError:
        logger.warning("cache indisponível (leitura); seguindo sem cache")
        return None
    if raw is None:
        return None
    try:
        return WeatherResponse.model_validate_json(raw)
    except ValidationError:
        # Entrada gravada por uma versão anterior do formato (ex.: antes de trocar de
        # provedor). Tratar como "não achei": o dado novo sobrescreve o velho.
        logger.warning("entrada de cache com formato antigo; ignorando")
        return None


async def set_weather(
    r: redis.Redis, city: str, day: dt.date, value: WeatherResponse, utc_offset_s: int
) -> None:
    # "Agora" no fuso da cidade: `day` é um dia local, então "hoje" também precisa
    # ser. Com a data UTC, às 22h em São Paulo já seria "amanhã" e o dia de hoje
    # cairia no TTL de passado (7 dias), ainda incompleto.
    now = dt.datetime.now(dt.timezone(dt.timedelta(seconds=utc_offset_s)))
    ttl = cache_ttl_seconds(day, now)
    try:
        await r.setex(_key(city, day), ttl, value.model_dump_json())
    except redis.RedisError:
        logger.warning("cache indisponível (escrita); resposta segue sem ser guardada")


async def get_place(r: redis.Redis, city: str) -> Place | None:
    try:
        raw = await r.get(_geo_key(city))
    except redis.RedisError:
        logger.warning("cache indisponível (leitura); seguindo sem cache")
        return None
    if raw is None:
        return None
    try:
        return Place.model_validate_json(raw)
    except ValidationError:
        logger.warning("entrada de cache com formato antigo; ignorando")
        return None


async def set_place(r: redis.Redis, city: str, place: Place) -> None:
    try:
        await r.setex(_geo_key(city), GEO_TTL_S, place.model_dump_json())
    except redis.RedisError:
        logger.warning("cache indisponível (escrita); resposta segue sem ser guardada")
