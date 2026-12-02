"""Tradução do `weather_code` da Open-Meteo para texto em português.

A Open-Meteo não devolve uma descrição ("nublado"): devolve um número, o código
WMO do pior tempo do dia. Este módulo é o único lugar que sabe o que cada
número significa.
"""

# Tabela: código WMO -> texto. Um dicionário é uma "tabela de consulta": em vez de
# um if para cada código, você escreve os pares uma vez e procura pela chave.
WMO_DESCRIPTIONS: dict[int, str] = {
    0: "céu limpo",
    1: "predomínio de céu limpo",
    2: "parcialmente nublado",
    3: "nublado",
    45: "neblina",
    48: "neblina com geada",
    51: "garoa fraca",
    53: "garoa moderada",
    55: "garoa forte",
    56: "garoa congelante fraca",
    57: "garoa congelante forte",
    61: "chuva fraca",
    63: "chuva moderada",
    65: "chuva forte",
    66: "chuva congelante fraca",
    67: "chuva congelante forte",
    71: "neve fraca",
    73: "neve moderada",
    75: "neve forte",
    77: "grãos de neve",
    80: "pancadas de chuva fracas",
    81: "pancadas de chuva moderadas",
    82: "pancadas de chuva violentas",
    85: "pancadas de neve fracas",
    86: "pancadas de neve fortes",
    95: "trovoada",
    96: "trovoada com granizo fraco",
    99: "trovoada com granizo forte",
}

UNKNOWN = "condição não informada"


def describe_weather_code(code: int | None) -> str:
    """Descrição curta, em português, do código WMO de um dia.

    `code` pode ser None (o provedor não informou) ou um número fora da tabela:
    nos dois casos devolve um texto genérico, nunca levanta exceção.
    """
    if code is None:
        return UNKNOWN
    # .get(chave, padrão): devolve o padrão se a chave não existir (sem KeyError).
    return WMO_DESCRIPTIONS.get(code, UNKNOWN)
