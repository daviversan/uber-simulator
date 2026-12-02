"""Tipos que viajam entre o workflow e as activities.

Tudo que passa por ali vira JSON e fica gravado no histórico do Temporal. Por isso:
- só tipos simples (str, int, float, list, dict, dataclass), nada de datetime;
- dados pequenos: o PDF NÃO passa por aqui, só o caminho do arquivo (ver activities.render_pdf).
"""
from dataclasses import dataclass


@dataclass
class ReportInput:
    """Pedido de relatório. Os defaults descrevem o relatório da meia-noite."""

    # None = todas as cidades de app/cities.py.
    city_ids: list[str] | None = None
    # "YYYY-MM-DD" no fuso `timezone`. None = ontem (o dia que acabou de fechar).
    date: str | None = None
    # Vem no pedido, não do .env lido dentro do workflow: o workflow só usa o que recebe,
    # então reexecutá-lo amanhã dá o mesmo resultado mesmo que o .env mude.
    timezone: str = "America/Sao_Paulo"
    # None = REPORT_EMAIL_TO do .env (lido pela activity, que pode ler o ambiente).
    email_to: str | None = None


@dataclass
class DriverRow:
    driver_id: str
    points: int        # quantas posições o motorista mandou no dia
    km: float          # distância percorrida (soma dos trechos entre posições seguidas)
    first_seen: str    # "HH:MM", no fuso do relatório
    last_seen: str


@dataclass
class CityReport:
    city_id: str
    city_name: str
    drivers: list[DriverRow]
    # Resposta do serviço weather. None = clima indisponível (o motivo vai em weather_note).
    weather: dict | None
    weather_note: str | None = None


@dataclass
class Report:
    date: str
    timezone: str
    cities: list[CityReport]


@dataclass
class ReportResult:
    """O que o workflow devolve (aparece na Temporal UI como resultado)."""

    date: str
    driver_counts: dict[str, int]
    pdf_path: str
    email: str
