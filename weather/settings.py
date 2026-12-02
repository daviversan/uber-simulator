"""Configuração lida de variáveis de ambiente (REDIS_URL vira settings.redis_url).

A Open-Meteo não usa chave nem cadastro, então não há segredo aqui. As URLs são
configuráveis para apontar para um servidor falso em testes.
"""
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    openmeteo_geocoding_url: str = "https://geocoding-api.open-meteo.com"
    openmeteo_forecast_url: str = "https://api.open-meteo.com"
    redis_url: str = "redis://redis:6379/0"
    # Teto de espera por chamada ao provedor. Sem timeout, um provedor travado
    # prende o chamador (e o worker do Temporal, no 4b) para sempre.
    http_timeout_s: float = 10.0


settings = Settings()
