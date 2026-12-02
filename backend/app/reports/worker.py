"""Processo do report-worker: executa workflows e activities, e mantém a Schedule diária.

    python -m app.reports.worker

O worker não recebe requisições: ele PUXA tarefas da fila (task queue) no servidor
Temporal. Por isso pode cair e voltar sem perder nada: a tarefa fica na fila esperando.
"""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
)
from temporalio.worker import Worker

from app.reports import activities
from app.reports.data import ReportInput
from app.reports.workflows import CityReportWorkflow
from app.settings import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SCHEDULE_ID = "daily-report"


def daily_schedule() -> Schedule:
    return Schedule(
        # O que fazer: iniciar o workflow para todas as cidades, dia = ontem (defaults).
        # O servidor acrescenta a hora ao id (daily-report-2026-11-30T03:00:00Z), então
        # cada noite é uma execução separada na UI.
        action=ScheduleActionStartWorkflow(
            CityReportWorkflow.run, ReportInput(timezone=settings.report_tz),
            id=SCHEDULE_ID, task_queue=settings.report_task_queue),
        # Quando: 00:00 todo dia, no fuso do relatório (não em UTC).
        spec=ScheduleSpec(cron_expressions=["0 0 * * *"], time_zone_name=settings.report_tz),
        policy=SchedulePolicy(
            # Se o relatório de ontem ainda estiver rodando (ex.: e-mail insistindo), não
            # começa outro por cima.
            overlap=ScheduleOverlapPolicy.SKIP,
            # Se o PRÓPRIO servidor Temporal estava fora do ar à meia-noite, roda a
            # execução perdida quando voltar, desde que seja no mesmo dia.
            catchup_window=timedelta(days=1),
        ),
    )


async def ensure_schedule(client: Client) -> None:
    """Cria a Schedule, ou atualiza se já existir. Idempotente: roda a cada boot do
    worker, e mudar REPORT_TZ no .env passa a valer no próximo boot."""
    schedule = daily_schedule()
    try:
        await client.create_schedule(SCHEDULE_ID, schedule)
        logger.info("Schedule %s criada (00:00 %s)", SCHEDULE_ID, settings.report_tz)
    except ScheduleAlreadyRunningError:
        await client.get_schedule_handle(SCHEDULE_ID).update(lambda _: ScheduleUpdate(schedule=schedule))
        logger.info("Schedule %s atualizada (00:00 %s)", SCHEDULE_ID, settings.report_tz)


async def main() -> None:
    client = await Client.connect(settings.temporal_address)
    await ensure_schedule(client)
    # Threads para as activities síncronas (render_pdf, send_email): sem isso, o
    # smtplib esperando o Gmail travaria o event loop e todo o resto do worker.
    with ThreadPoolExecutor(max_workers=4) as executor:
        worker = Worker(
            client,
            task_queue=settings.report_task_queue,
            workflows=[CityReportWorkflow],
            activities=[activities.yesterday, activities.fetch_drivers, activities.fetch_weather,
                        activities.render_pdf, activities.send_email],
            activity_executor=executor,
        )
        logger.info("worker escutando a fila %r em %s", settings.report_task_queue, settings.temporal_address)
        await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
