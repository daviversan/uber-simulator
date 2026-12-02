"""Tools que o LLM pode chamar para consultar a frota.

Cada tool tem duas metades:
- a função Python, que executa de verdade (reusa store.py e o Postgres);
- o schema em TOOL_SCHEMAS, que é tudo o que o modelo vê: nome, descrição e
  parâmetros. O modelo nunca lê o código; a descrição é o "prompt" da tool.

Pensado para um modelo pequeno (3B): poucas tools, parâmetros simples, cidade
como enum (o modelo não consegue inventar uma) e resultados curtos, porque tudo
divide a mesma janela de contexto de ~4096 tokens.
"""
import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as redis
from sqlalchemy import func, select

from app import store
from app.ai import rag
from app.cities import CITIES, nearest_city
from app.db import async_session
from app.geo import haversine_m
from app.models import Position
from app.settings import settings

# Quem anda grava posição a cada ~1 s; sem deslocamento há 15 s = parado.
STOPPED_AFTER_S = 15
MAX_ITEMS = 10

logger = logging.getLogger(__name__)


def _age_s(iso_timestamp: str) -> int:
    return int((datetime.now(timezone.utc) - datetime.fromisoformat(iso_timestamp)).total_seconds())


def _duration(seconds: int | None) -> str | None:
    """Duração já em texto. LLM é ruim de aritmética: recebendo 960902 s, o
    modelo de 3B respondeu "16 minutos" (são 11 dias). A conta fica no código."""
    if seconds is None:
        return None
    for unit_s, name in ((86400, "dias"), (3600, "h"), (60, "min")):
        if seconds >= unit_s:
            return f"{seconds // unit_s} {name}"
    return f"{seconds} s"


def _is_active(driver: dict[str, Any]) -> bool:
    """Mesmo critério do job de limpeza: sem sinal há stale_after_s = inativo.
    Sem isso, motoristas que sobraram no Redis de sessões antigas contam como ativos."""
    return _age_s(driver["timestamp"]) <= settings.stale_after_s


async def _active_drivers(r: redis.Redis) -> list[dict[str, Any]]:
    return [d for d in (await store.get_all(r)).values() if _is_active(d)]


async def _last_moves(driver_ids: list[str]) -> dict[str, datetime]:
    """Último deslocamento real de cada motorista.

    O Redis não serve para isso: o heartbeat de quem está parado renova o
    timestamp mas mantém as coordenadas (ver ingest.py). A última linha em
    `positions` é o último deslocamento >= min_move_m.
    """
    if not driver_ids:
        return {}
    query = (
        select(Position.driver_id, func.max(Position.recorded_at))
        .where(Position.driver_id.in_(driver_ids))
        .group_by(Position.driver_id)
    )
    async with async_session() as session:
        return dict((await session.execute(query)).all())


async def _describe(drivers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Formato compacto e igual em todas as tools: menos tokens, menos confusão."""
    moves = await _last_moves([d["driver_id"] for d in drivers])
    now = datetime.now(timezone.utc)
    result = []
    for d in drivers:
        last_move = moves.get(d["driver_id"])
        stopped_for = int((now - last_move).total_seconds()) if last_move else None
        result.append({
            "driver_id": d["driver_id"],
            "cidade": CITIES[nearest_city(d["latitude"], d["longitude"])]["name"],
            "lat": round(d["latitude"], 5),
            "lon": round(d["longitude"], 5),
            "ativo": _is_active(d),
            "parado": stopped_for is None or stopped_for > STOPPED_AFTER_S,
            "ultimo_movimento_ha": _duration(stopped_for),
            "ultimo_sinal_ha": _duration(_age_s(d["timestamp"])),
            "origem": "app (humano)" if d.get("source") == "app" else "simulador",
        })
    return result


# --- As tools -----------------------------------------------------------------

async def fleet_summary(r: redis.Redis, city_id: str | None = None) -> dict[str, Any]:
    # city_id opcional: o modelo pedia fleet_summary(city_id=...) para perguntas
    # sobre uma cidade, e a tool sem parâmetro falhava. A API se adapta ao uso natural.
    drivers = await _active_drivers(r)
    by_city = {info["name"]: 0 for info in CITIES.values()}
    for d in drivers:
        by_city[CITIES[nearest_city(d["latitude"], d["longitude"])]["name"]] += 1
    if city_id in CITIES:
        name = CITIES[city_id]["name"]
        return {"cidade": name, "motoristas_ativos": by_city[name], "total_motoristas_ativos": len(drivers)}
    return {"total_motoristas_ativos": len(drivers), "por_cidade": by_city}


async def drivers_in_city(r: redis.Redis, city_id: str) -> dict[str, Any]:
    if city_id not in CITIES:
        return {"error": f"cidade desconhecida: {city_id}. Use uma de {list(CITIES)}"}
    in_city = [
        d for d in await _active_drivers(r)
        if nearest_city(d["latitude"], d["longitude"]) == city_id
    ]
    in_city.sort(key=lambda d: d["driver_id"])
    return {
        "cidade": CITIES[city_id]["name"],
        "total": len(in_city),
        "mostrando": min(len(in_city), MAX_ITEMS),
        "motoristas": await _describe(in_city[:MAX_ITEMS]),
    }


async def find_nearby_drivers(r: redis.Redis, lat: float, lon: float, radius_km: float = 2.0) -> dict[str, Any]:
    """Amplia o raio sozinha (pedido -> 5 -> 15 km) se não achar ninguém.

    Antes isso era instrução para o modelo, e o 3B respondia "vou tentar com raio
    maior" sem chamar a tool de novo. O que é determinístico fica no código.
    """
    radius_km = min(max(radius_km, 0.1), 50.0)  # o modelo às vezes pede raios absurdos
    for radius in dict.fromkeys([radius_km, max(radius_km, 5.0), max(radius_km, 15.0)]):
        nearby = [d for d in await store.get_nearby(r, lat, lon, radius) if _is_active(d)]
        if nearby:
            break
    for d in nearby:
        d["_dist"] = haversine_m(lat, lon, d["latitude"], d["longitude"])
    nearby.sort(key=lambda d: d["_dist"])
    described = await _describe(nearby[:MAX_ITEMS])
    for item, d in zip(described, nearby):
        item["distancia_m"] = round(d["_dist"])
    return {"raio_usado_km": radius, "total": len(nearby), "motoristas": described}


async def get_driver_status(r: redis.Redis, driver_id: str) -> dict[str, Any]:
    driver = await store.get_one(r, driver_id.strip())
    if driver is None:
        return {"error": f"motorista {driver_id} não está no mapa (id errado ou ficou inativo)"}
    return (await _describe([driver]))[0]


async def search_manual(r: redis.Redis, question: str) -> dict[str, Any]:
    """RAG: os 3 trechos do Manual do Motorista mais parecidos com a pergunta.

    Sem corte por distância: no teste do 3c, perguntas relevantes e fora do assunto
    tiveram distâncias sobrepostas. Quem descarta trecho irrelevante é o modelo,
    instruído a dizer que o manual não trata do assunto.
    """
    hits = await rag.search(question, k=3)
    if not hits:
        return {"error": "o manual ainda não foi indexado: rode o job index_manual no painel Jobs"}
    # A instrução de uso vai junto dos trechos, não no system prompt: lá ela
    # "vazava" para as outras tools (o modelo procurava trechos no resultado do
    # fleet_summary e respondia que houve erro). Perto do dado, vale só para ele.
    return {
        "instrucao": (
            "Responda usando só estes trechos do manual e termine com 'Fonte: seção <nome da seção>'. "
            "Se nenhum trecho responde à pergunta, diga que o manual não trata desse assunto."
        ),
        "trechos": [{"secao": h["section"], "texto": h["content"]} for h in hits],
    }


# Nome -> função. O agente só executa o que está aqui: um nome inventado pelo
# modelo vira erro devolvido a ele, nunca uma chamada arbitrária.
TOOLS: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "fleet_summary": fleet_summary,
    "drivers_in_city": drivers_in_city,
    "find_nearby_drivers": find_nearby_drivers,
    "get_driver_status": get_driver_status,
    "search_manual": search_manual,
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "fleet_summary",
            "description": "Total de motoristas ativos agora, por cidade ou de uma cidade só.",
            "parameters": {
                "type": "object",
                "properties": {"city_id": {"type": "string", "enum": list(CITIES), "description": "opcional"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "drivers_in_city",
            "description": "Lista os motoristas ativos de uma cidade, com posição e se estão parados.",
            "parameters": {
                "type": "object",
                "properties": {"city_id": {"type": "string", "enum": list(CITIES)}},
                "required": ["city_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_nearby_drivers",
            "description": (
                "Motoristas ativos perto de um ponto, do mais próximo ao mais distante. "
                "Para um lugar conhecido (ex.: Avenida Paulista), use as coordenadas dele. "
                "Se não houver ninguém no raio, a busca amplia sozinha até 15 km."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "lat": {"type": "number", "description": "latitude"},
                    "lon": {"type": "number", "description": "longitude"},
                    "radius_km": {"type": "number", "description": "raio em km (padrão 2)"},
                },
                "required": ["lat", "lon"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_driver_status",
            "description": "Situação de um motorista: onde está, se está parado e há quanto tempo.",
            "parameters": {
                "type": "object",
                "properties": {"driver_id": {"type": "string", "description": "ex.: driver_003"}},
                "required": ["driver_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_manual",
            "description": (
                "Busca no Manual do Motorista: regras, tarifas, cancelamento, aeroportos, "
                "acidentes, sinal/inatividade, avaliação e pagamentos."
            ),
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string", "description": "a pergunta do usuário"}},
                "required": ["question"],
            },
        },
    },
]


async def run_tool(r: redis.Redis, name: str, raw_arguments: str) -> dict[str, Any]:
    """Executa a tool pedida pelo modelo. Qualquer problema volta como
    {"error": ...} para o próprio modelo, que pode corrigir e tentar de novo."""
    fn = TOOLS.get(name)
    if fn is None:
        return {"error": f"tool desconhecida: {name}"}
    try:
        arguments = json.loads(raw_arguments or "{}")
        # Modelo pequeno inventa parâmetros. Descartar os desconhecidos (com log)
        # é melhor que falhar: o resto do pedido costuma estar certo.
        accepted = inspect.signature(fn).parameters
        unknown = set(arguments) - set(accepted)
        if unknown:
            logger.warning("tool %s: argumentos ignorados %s", name, sorted(unknown))
        return await fn(r, **{k: v for k, v in arguments.items() if k in accepted})
    except (json.JSONDecodeError, TypeError) as exc:
        # TypeError = argumento faltando ou com nome errado.
        return {"error": f"argumentos inválidos para {name}: {exc}"}
    except Exception:
        # Ex.: Postgres fora do ar. O detalhe vai pro log, não pro modelo (nem pra tela).
        logger.exception("tool %s falhou", name)
        return {"error": f"falha interna ao executar {name}"}
