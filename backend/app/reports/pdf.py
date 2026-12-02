"""Monta o PDF do relatório com fpdf2. Função pura: recebe os dados, devolve bytes.

Separado da activity para poder ser testado sem Temporal, banco ou disco.
"""
import datetime as dt

from fpdf import FPDF
from fpdf.fonts import FontFace

from app.reports.data import CityReport, Report

HEADER_STYLE = FontFace(emphasis="BOLD", fill_color=(230, 230, 230))


def _latin1(value: object) -> str:
    """As fontes embutidas do PDF (Helvetica) só têm caracteres latin-1. "São Paulo" e
    "°C" cabem; um nome de cidade com outro alfabeto viraria exceção. Troca por "?"."""
    return str(value).encode("latin-1", "replace").decode("latin-1")


def _weather_line(city: CityReport) -> str:
    w = city.weather
    if w is None:
        return f"Clima indisponível ({city.weather_note or 'sem motivo informado'})."
    parts = [f"{w['description']}", f"{w['temp_min_c']:.0f} a {w['temp_max_c']:.0f} °C"]
    if w.get("precipitation_mm") is not None:
        parts.append(f"chuva {w['precipitation_mm']:.1f} mm")
    if w.get("rain_probability_pct") is not None:
        parts.append(f"chance de chuva {w['rain_probability_pct']}%")
    parts.append(f"vento até {w['wind_max_ms']:.1f} m/s")
    return "Clima: " + ", ".join(parts) + "."


def build_pdf(report: Report) -> bytes:
    day = dt.date.fromisoformat(report.date).strftime("%d/%m/%Y")
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, _latin1(f"Relatório diário de motoristas: {day}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=9)
    total = sum(len(city.drivers) for city in report.cities)
    pdf.cell(0, 5, _latin1(f"Dia no fuso {report.timezone}. {total} motorista(s) em "
                           f"{len(report.cities)} cidade(s)."), new_x="LMARGIN", new_y="NEXT")

    for city in report.cities:
        pdf.ln(5)
        pdf.set_font("Helvetica", "B", 13)
        pdf.cell(0, 8, _latin1(city.city_name), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=10)
        pdf.multi_cell(0, 5, _latin1(_weather_line(city)), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

        if not city.drivers:
            pdf.cell(0, 6, _latin1("Nenhum motorista registrou posição neste dia."),
                     new_x="LMARGIN", new_y="NEXT")
            continue

        with pdf.table(col_widths=(40, 25, 25, 30, 30), text_align=("LEFT", "RIGHT", "RIGHT", "CENTER", "CENTER"),
                       headings_style=HEADER_STYLE, line_height=6) as table:
            table.row(["Motorista", "Posições", "Km", "Primeiro sinal", "Último sinal"])
            for d in city.drivers:
                table.row([_latin1(d.driver_id), str(d.points), f"{d.km:.1f}", d.first_seen, d.last_seen])

        km = sum(d.km for d in city.drivers)
        pdf.set_font("Helvetica", "I", 9)
        pdf.cell(0, 6, _latin1(f"Total: {len(city.drivers)} motorista(s), {km:.1f} km."),
                 new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
