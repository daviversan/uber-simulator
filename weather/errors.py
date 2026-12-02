"""Falhas do domínio do serviço de clima, independentes do provedor.

O módulo que fala com o provedor (hoje openmeteo.py) levanta estas exceções;
main.py traduz cada uma num código HTTP. Por viverem aqui, trocar de provedor
não muda quem trata os erros.
"""


class WeatherError(Exception):
    """Base das falhas do serviço."""


class CityNotFound(WeatherError):
    """O provedor não conhece a cidade."""


class NoDataForDate(WeatherError):
    """O provedor não tem clima para esse dia (ex.: fora da janela que ele cobre)."""


class UpstreamError(WeatherError):
    """O provedor falhou (rede, timeout, limite de uso, resposta estranha).
    `timeout` separa "demorou demais" de "respondeu erro": o chamador pode
    tratar diferente (ex.: tentar de novo)."""

    def __init__(self, message: str, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout
