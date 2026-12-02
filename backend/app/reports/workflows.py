"""O workflow do relatório: a receita, sem efeito colateral próprio.

O Temporal grava cada passo concluído num histórico. Se o worker cair no meio, outro
(ou o mesmo, ao voltar) reexecuta este código do começo, e cada activity que já
terminou devolve o resultado gravado em vez de rodar de novo. Para isso funcionar,
o código do workflow tem de ser DETERMINÍSTICO: mesma entrada e mesmo histórico,
mesmas decisões. Logo, aqui dentro:
- nada de datetime.now(), random, rede, banco ou disco: isso é trabalho de activity;
- a hora vem de workflow.now() (a hora gravada no histórico, igual em toda reexecução).
O SDK roda este arquivo num "sandbox" que barra boa parte desses erros.
"""
import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

# Módulos de fora (SQLAlchemy, httpx...) importados sem o sandbox: são carregados uma
# vez só. É seguro porque o workflow só usa as REFERÊNCIAS às activities, não as executa.
with workflow.unsafe.imports_passed_through():
    from app.cities import CITIES
    from app.reports import activities
    from app.reports.data import CityReport, Report, ReportInput, ReportResult

# Leitura no banco: rápida; se falhar, tenta algumas vezes e desiste (o erro aparece na UI).
DB_RETRY = RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=5)

# Clima: o serviço pode estar fora do ar. Tenta por até 10 minutos, com espera dobrando
# (2 s, 4 s, 8 s... até 1 min entre tentativas). Dá tempo de subir o serviço de novo.
WEATHER_RETRY = RetryPolicy(initial_interval=timedelta(seconds=2), backoff_coefficient=2,
                            maximum_interval=timedelta(minutes=1))
WEATHER_GIVE_UP = timedelta(minutes=10)

# E-mail: o Gmail pode recusar por um tempo (limite, rede). Insiste por até 1 hora.
EMAIL_RETRY = RetryPolicy(initial_interval=timedelta(seconds=10), maximum_interval=timedelta(minutes=5))


@workflow.defn
class CityReportWorkflow:
    @workflow.run
    async def run(self, request: ReportInput) -> ReportResult:
        city_ids = request.city_ids or list(CITIES)
        unknown = [c for c in city_ids if c not in CITIES]
        if unknown:
            # Erro de entrada: falha o workflow na hora, sem retry (repetir não conserta).
            raise ApplicationError(f"cidade(s) desconhecida(s): {unknown}", non_retryable=True)

        # Sem data = ontem no fuso do relatório. A Schedule dispara à 00:00, então
        # "ontem" é o dia que acabou de fechar. A conta de fuso mora numa activity porque
        # o sandbox do workflow não deixa usar zoneinfo (ver activities.yesterday).
        day = request.date or await workflow.execute_local_activity(
            activities.yesterday, args=[workflow.now().isoformat(), request.timezone],
            start_to_close_timeout=timedelta(seconds=10))
        workflow.logger.info("relatório de %s para %s", day, city_ids)

        drivers = await workflow.execute_activity(
            activities.fetch_drivers, args=[day, request.timezone, city_ids],
            start_to_close_timeout=timedelta(minutes=1), retry_policy=DB_RETRY)

        # As cidades são independentes: busca o clima de todas EM PARALELO.
        # asyncio.gather dentro de workflow é determinístico (o SDK controla o event loop).
        weather = await asyncio.gather(*(self._weather(CITIES[c]["name"], day) for c in city_ids))

        report = Report(date=day, timezone=request.timezone, cities=[
            CityReport(city_id=c, city_name=CITIES[c]["name"], drivers=drivers[c], weather=w, weather_note=note)
            for c, (w, note) in zip(city_ids, weather)
        ])

        pdf_path = await workflow.execute_activity(
            activities.render_pdf, report,
            start_to_close_timeout=timedelta(minutes=1), retry_policy=RetryPolicy(maximum_attempts=3))

        subject = f"Relatório de motoristas - {day}"
        email = await workflow.execute_activity(
            activities.send_email, args=[pdf_path, subject, request.email_to],
            start_to_close_timeout=timedelta(minutes=1), schedule_to_close_timeout=timedelta(hours=1),
            retry_policy=EMAIL_RETRY)

        return ReportResult(date=day, driver_counts={c: len(drivers[c]) for c in city_ids},
                            pdf_path=pdf_path, email=email)

    async def _weather(self, city_name: str, day: str) -> tuple[dict | None, str | None]:
        """Clima da cidade, ou (None, motivo). O clima enfeita o relatório: se faltar,
        o relatório sai assim mesmo (degradação graciosa), em vez de não sair."""
        try:
            data = await workflow.execute_activity(
                activities.fetch_weather, args=[city_name, day],
                start_to_close_timeout=timedelta(seconds=30), schedule_to_close_timeout=WEATHER_GIVE_UP,
                retry_policy=WEATHER_RETRY)
            return data, None
        except ActivityError as exc:
            # exc.cause é o erro original da activity (ex.: WeatherNotFound) ou o timeout final.
            cause = exc.cause
            note = getattr(cause, "type", None) or type(cause).__name__
            workflow.logger.warning("sem clima para %s em %s: %s", city_name, day, cause)
            return None, "não encontrado" if note == "WeatherNotFound" else "serviço de clima falhou"
