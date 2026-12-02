"""Dispara um relatório na mão e espera o resultado (antes do botão do admin, no 4c).

    docker compose exec report-worker python -m app.reports.cli --city sao_paulo --date 2026-11-12
    docker compose exec report-worker python -m app.reports.cli            # todas as cidades, ontem

Este processo é só um CLIENTE: pede ao servidor Temporal para iniciar o workflow e
espera. Quem executa é o report-worker. Fechar este comando não cancela o relatório.
"""
import argparse
import asyncio

from temporalio.client import Client

from app.reports.data import ReportInput
from app.reports.workflows import CityReportWorkflow
from app.settings import settings


async def main() -> None:
    parser = argparse.ArgumentParser(description="Gera um relatório de motoristas.")
    parser.add_argument("--city", action="append", dest="cities", help="city_id (repita para várias)")
    parser.add_argument("--date", help="YYYY-MM-DD no fuso REPORT_TZ (padrão: ontem)")
    parser.add_argument("--email", help="destinatário (padrão: REPORT_EMAIL_TO)")
    args = parser.parse_args()

    client = await Client.connect(settings.temporal_address)
    request = ReportInput(city_ids=args.cities, date=args.date, timezone=settings.report_tz, email_to=args.email)
    # Id legível e previsível: dois pedidos iguais ao mesmo tempo não viram dois
    # relatórios (o segundo falha com WorkflowAlreadyStartedError).
    workflow_id = f"report-{'-'.join(args.cities or ['todas'])}-{args.date or 'ontem'}"
    handle = await client.start_workflow(
        CityReportWorkflow.run, request, id=workflow_id, task_queue=settings.report_task_queue)
    print(f"iniciado: {workflow_id}  (http://localhost:8233/namespaces/default/workflows/{workflow_id})")
    print(await handle.result())


if __name__ == "__main__":
    asyncio.run(main())
