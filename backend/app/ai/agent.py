"""O loop do agente: o LLM não sabe nada da frota, ele decide QUAL tool chamar.

    pergunta ──▶ modelo ──▶ pediu tool? ──sim──▶ executa ──▶ devolve resultado ──┐
                   ▲                                                            │
                   └────────────────────────────────────────────────────────────┘
                              não ──▶ resposta em texto (fim)

Escrito à mão, sem framework, para o conceito ficar visível.
"""
import json
import logging
from typing import Any

import openai
import redis.asyncio as redis

from app.ai.llm import client
from app.ai.tools import TOOL_SCHEMAS, run_tool
from app.cities import CITIES
from app.settings import settings

logger = logging.getLogger(__name__)

# Teto de voltas do loop: um modelo confuso pode pedir tools para sempre.
MAX_STEPS = 5
# Histórico guardado por conversa (mensagens, não pares): 10 = 5 perguntas e respostas.
HISTORY_LIMIT = 10
HISTORY_TTL_S = 3600

SYSTEM_PROMPT = f"""Você é o assistente do painel de operações de uma frota de motoristas.
Você consulta dados ao vivo da frota e o Manual do Motorista.
Responda sempre em português do Brasil, em no máximo 3 frases.

Regras:
- Você mesmo chama as tools. Nunca peça ao usuário para chamar uma tool.
- Dados da frota (quantidades, posições, quem está parado) só vêm das tools.
- Chame as tools a CADA pergunta, mesmo que o assunto já tenha aparecido na conversa:
  a frota muda a cada segundo e respostas anteriores ficam desatualizadas.
- Pergunta sobre um motorista específico: sempre chame get_driver_status.
- Nunca invente motoristas, números, posições ou durações. Use os valores das tools como vieram.
- Sempre cite o driver_id de cada motorista que mencionar (ex.: driver_003).
- Se a tool devolver "error", explique o problema em vez de inventar.
- Regras, tarifas, políticas e procedimentos só vêm do manual: chame search_manual.
- Só responda sobre a frota e o manual. Outros assuntos: diga que não pode ajudar com isso.

Cidades (city_id: nome): {", ".join(f"{cid}: {info['name']}" for cid, info in CITIES.items())}."""


class LlmUnavailable(Exception):
    """O Ollama não respondeu ou o modelo não está baixado. Vira erro claro na tela;
    o resto do sistema (mapa, jobs) segue funcionando."""


def _history_key(conversation_id: str) -> str:
    return f"chat:{conversation_id}"


async def _load_history(r: redis.Redis, conversation_id: str) -> list[dict[str, Any]]:
    # Redis, não memória do processo: a próxima mensagem pode cair em outra das 4 APIs.
    return [json.loads(m) for m in await r.lrange(_history_key(conversation_id), 0, -1)]


async def _save_turn(r: redis.Redis, conversation_id: str, question: str, answer: str) -> None:
    """Guarda só pergunta e resposta final, sem os resultados das tools: eles
    estourariam a janela de contexto em poucas perguntas e envelhecem em segundos."""
    key = _history_key(conversation_id)
    async with r.pipeline(transaction=True) as pipe:
        pipe.rpush(key, json.dumps({"role": "user", "content": question}))
        pipe.rpush(key, json.dumps({"role": "assistant", "content": answer}))
        pipe.ltrim(key, -HISTORY_LIMIT, -1)
        pipe.expire(key, HISTORY_TTL_S)
        await pipe.execute()


async def _complete(messages: list[dict[str, Any]]):
    try:
        return await client.chat.completions.create(
            model=settings.llm_model,
            messages=messages,
            tools=TOOL_SCHEMAS,
            # Sem tool_choice: o endpoint /v1 do Ollama ignora "required" (medido no 3c).
            # Baixa: queremos a mesma tool para a mesma pergunta, não criatividade.
            temperature=0.1,
        )
    except openai.NotFoundError:
        raise LlmUnavailable(f"modelo {settings.llm_model} não está baixado (veja o serviço ollama-pull)")
    except (openai.APIConnectionError, openai.APITimeoutError):
        raise LlmUnavailable("o servidor de LLM (Ollama) não respondeu; tente de novo em instantes")


def _driver_ids(value: Any) -> set[str]:
    """Valores do campo driver_id em qualquer nível do resultado de uma tool.
    Estrutural, não regex: motoristas do app escolhem o próprio id no join."""
    if isinstance(value, dict):
        found = {value["driver_id"]} if isinstance(value.get("driver_id"), str) else set()
        return found.union(*(_driver_ids(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(_driver_ids(v) for v in value))
    return set()


async def chat(r: redis.Redis, conversation_id: str, question: str) -> dict[str, Any]:
    history = await _load_history(r, conversation_id)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *history, {"role": "user", "content": question}]

    tool_log: list[dict[str, Any]] = []   # o que o modelo chamou (vai pra tela: didático)
    seen_driver_ids: set[str] = set()     # ids que vieram de tools (para destacar no mapa)

    for step in range(MAX_STEPS):
        response = await _complete(messages)
        msg = response.choices[0].message
        logger.info(
            "chat %s passo %d: prompt=%d tokens, tools=%s",
            conversation_id, step, response.usage.prompt_tokens,
            [c.function.name for c in msg.tool_calls or []],
        )

        if not msg.tool_calls:
            answer = (msg.content or "").strip() or "Não consegui gerar uma resposta."
            break

        # A resposta do modelo (com os pedidos de tool) entra no histórico desta
        # rodada: na próxima volta ele precisa ver o que pediu e o que recebeu.
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            result = await run_tool(r, call.function.name, call.function.arguments)
            tool_log.append({"name": call.function.name, "arguments": call.function.arguments})
            result_json = json.dumps(result, ensure_ascii=False)
            seen_driver_ids |= _driver_ids(result)
            # tool_call_id liga cada resultado ao pedido certo (pode haver vários por volta).
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result_json})
    else:
        answer = "A pergunta exigiu consultas demais; tente ser mais específico."

    await _save_turn(r, conversation_id, question, answer)

    # Destacar no mapa: só ids que vieram de uma tool E aparecem na resposta.
    # Decidido em código, não pelo modelo: menos uma chance de um 3B errar.
    # Sem diferenciar maiúsculas: o modelo às vezes escreve "Driver_008".
    lowered = answer.lower()
    mentioned = sorted((d for d in seen_driver_ids if d.lower() in lowered), key=lambda d: lowered.index(d.lower()))
    return {"reply": answer, "tools": tool_log, "highlight_driver_id": mentioned[0] if mentioned else None}
