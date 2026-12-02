"""Configuração lida de variáveis de ambiente (ex.: MIN_MOVE_M=10 vira settings.min_move_m)."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    redis_url: str = "redis://redis:6379/0"
    database_url: str = "postgresql+asyncpg://uber:uber@postgres:5432/uber"

    # Filtro de movimento: deslocamentos menores que isto são ruído de GPS.
    min_move_m: float = 10.0
    # Parado, o motorista reenvia a posição a cada heartbeat_s para provar que está vivo.
    heartbeat_s: float = 30.0
    # Sem notícias há stale_after_s, o job de limpeza tira o motorista do mapa.
    stale_after_s: float = 300.0

    # LLM local (Ollama). /v1 é o endpoint compatível com a API da OpenAI: usamos
    # o SDK `openai` e trocar de provedor vira só mudar estas variáveis.
    llm_base_url: str = "http://ollama:11434/v1"
    llm_model: str = "qwen2.5:3b"
    # Multilíngue: manual e perguntas são em português. No teste do 3c o
    # nomic-embed-text (treinado em inglês) achou o trecho certo em 4/8 perguntas;
    # este, em 8/8. Mesma dimensão (768), então a tabela não muda.
    embed_model: str = "paraphrase-multilingual"

    # Relatório diário (use case 4). Lidos pelo report-worker.
    temporal_address: str = "temporal:7233"
    # Fila onde o worker escuta. Quem inicia um workflow (Schedule, CLI, API no 4c)
    # precisa usar o mesmo nome, senão a tarefa fica esperando um worker que não existe.
    report_task_queue: str = "reports"
    # Fuso que define o "dia" do relatório e a hora da Schedule (meia-noite AQUI).
    report_tz: str = "America/Sao_Paulo"
    weather_url: str = "http://weather:8000"
    # Endereço da Temporal UI como o NAVEGADOR enxerga (porta publicada no host), para
    # os links do admin. Não é o endereço interno do compose.
    temporal_ui_url: str = "http://localhost:8233"
    # Onde o PDF é gravado. /app é o ./backend montado: o arquivo aparece em backend/reports-out.
    reports_dir: str = "/app/reports-out"
    # Gmail: smtp.gmail.com:587 com STARTTLS e senha de app (não a senha da conta).
    # SMTP_USER vazio = o relatório é gerado e gravado, mas o e-mail é pulado.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    report_email_to: str = ""

    @field_validator("report_tz")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        # Falha no boot, não à meia-noite: um fuso digitado errado no .env apareceria
        # só quando a Schedule disparasse.
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"REPORT_TZ desconhecido: {value!r} (use um nome IANA, ex.: America/Sao_Paulo)")
        return value

    @model_validator(mode="after")
    def _heartbeat_well_below_stale(self) -> "Settings":
        # Folga para perder até 3 heartbeats seguidos sem o motorista sumir do mapa.
        if self.heartbeat_s * 3 > self.stale_after_s:
            raise ValueError("heartbeat_s deve ser <= stale_after_s / 3")
        return self


settings = Settings()
