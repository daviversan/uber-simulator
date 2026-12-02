"""O lado CLIENTE do Temporal, usado pela API: iniciar e consultar relatórios.

A API não executa o relatório: ela pede ao servidor Temporal para iniciar o workflow
e devolve o id na hora. Quem executa é o report-worker. Se a API cair um segundo
depois, o relatório continua.

Conexão preguiçosa: a API conecta no primeiro uso, não no boot. Assim o mapa e o chat
sobem mesmo com o Temporal fora do ar (isolar falhas); só a aba Relatórios reclama.
"""
import asyncio
import hashlib

from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy

from app.reports.data import ReportInput, ReportResult
from app.reports.worker import SCHEDULE_ID
from app.reports.workflows import CityReportWorkflow
from app.settings import settings


class TemporalUnavailable(Exception):
    """O servidor Temporal não respondeu."""


_client: Client | None = None
_lock = asyncio.Lock()


async def get_client() -> Client:
    """Um cliente por processo, criado no primeiro uso e reaproveitado.

    O lock evita que dois pedidos simultâneos abram duas conexões. Depois de criado,
    o cliente se reconecta sozinho se o servidor reiniciar.
    """
    global _client
    async with _lock:
        if _client is None:
            try:
                _client = await asyncio.wait_for(Client.connect(settings.temporal_address), timeout=5)
            except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
                raise TemporalUnavailable(f"Temporal indisponível em {settings.temporal_address}: {exc}") from exc
    return _client


def ui_url(workflow_id: str, run_id: str | None = None) -> str:
    """Link da execução na Temporal UI (para o admin abrir e ver o histórico)."""
    path = f"{workflow_id}/{run_id}/history" if run_id else workflow_id
    return f"{settings.temporal_ui_url}/namespaces/default/workflows/{path}"


def report_workflow_id(city_id: str | None, day: str, email_to: str | None) -> str:
    """O id descreve o PEDIDO: mesma cidade, dia e destinatário = mesmo id.

    É o que dá sentido à política de conflito: só pode haver uma execução ABERTA por id.
    Terminada, o id pode ser reutilizado (gerar de novo o mesmo relatório funciona).
    O e-mail distingue pedidos (Ana e Bia recebem PDFs diferentes), mas não vai em texto no
    id, que aparece na Temporal UI: entra só um hash curto (sem diferenciar maiúsculas).
    """
    parts = ["report", city_id or "todas", day]
    if email_to:
        parts.append(hashlib.sha1(email_to.lower().encode()).hexdigest()[:8])
    return "-".join(parts)


async def start_report(city_id: str | None, day: str, email_to: str | None) -> dict:
    """Inicia um relatório e devolve na hora (não espera terminar)."""
    client = await get_client()
    request = ReportInput(city_ids=[city_id] if city_id else None, date=day,
                          timezone=settings.report_tz, email_to=email_to)

    workflow_id = report_workflow_id(city_id, day, email_to)
    # Mesmo id ainda rodando (duplo clique): devolve a execução em andamento, sem erro e sem
    # criar outra. FAIL daria erro ao admin; TERMINATE_EXISTING poderia cortar um e-mail no meio.
    conflict_policy = WorkflowIDConflictPolicy.USE_EXISTING

    handle = await client.start_workflow(
        CityReportWorkflow.run, request, id=workflow_id,
        task_queue=settings.report_task_queue, id_conflict_policy=conflict_policy)
    return {"workflow_id": handle.id, "run_id": handle.result_run_id,
            "ui_url": ui_url(handle.id, handle.result_run_id)}


async def report_status(workflow_id: str) -> dict:
    """Estado de uma execução: rodando (e em que activity), concluída ou falhou."""
    client = await get_client()
    handle = client.get_workflow_handle(workflow_id, result_type=ReportResult)
    desc = await handle.describe()
    status = desc.status.name if desc.status else "UNKNOWN"
    out: dict = {"workflow_id": workflow_id, "status": status, "ui_url": ui_url(workflow_id, desc.run_id),
                 "started_at": desc.start_time.isoformat(),
                 "closed_at": desc.close_time.isoformat() if desc.close_time else None}

    if desc.status == WorkflowExecutionStatus.RUNNING:
        # O que está pendente agora, com o nº da tentativa: é aqui que o retry aparece.
        out["pending"] = [
            {"activity": p.activity_type.name, "attempt": p.attempt,
             "last_failure": p.last_failure.message or None}
            for p in desc.raw_description.pending_activities
        ]
    elif desc.status == WorkflowExecutionStatus.COMPLETED:
        result = await handle.result()  # já terminou: devolve o resultado gravado, sem esperar
        out["result"] = {"date": result.date, "driver_counts": result.driver_counts,
                         "pdf_path": result.pdf_path, "email": result.email}
    elif desc.status == WorkflowExecutionStatus.FAILED:
        try:
            await handle.result()
        except WorkflowFailureError as exc:
            out["error"] = str(exc.cause or exc)
    return out


async def overview() -> dict:
    """Próxima execução da Schedule e as últimas execuções de relatório."""
    client = await get_client()
    schedule = await client.get_schedule_handle(SCHEDULE_ID).describe()
    upcoming = schedule.info.next_action_times
    # Consulta de visibilidade (o "SQL" do Temporal). Filtra pelo prefixo para deixar
    # de fora as execuções dos testes (test-...).
    query = ('WorkflowType = "CityReportWorkflow" AND '
             '(WorkflowId STARTS_WITH "report-" OR WorkflowId STARTS_WITH "daily-report")')
    recent = [
        {"workflow_id": w.id, "status": w.status.name if w.status else "UNKNOWN",
         "started_at": w.start_time.isoformat(), "ui_url": ui_url(w.id, w.run_id)}
        async for w in client.list_workflows(query, limit=8)
    ]
    return {"next_run": upcoming[0].isoformat() if upcoming else None,
            "schedule_tz": settings.report_tz, "recent": recent}
