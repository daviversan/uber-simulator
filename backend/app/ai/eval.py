"""Avaliação repetida do chat: cada pergunta N vezes, com checagem automática.

Uso (com a stack no ar e o manual indexado):
    docker compose exec api_1 python -m app.ai.eval        # 3 rodadas
    docker compose exec api_1 python -m app.ai.eval 5      # 5 rodadas

Por que repetir: o mesmo modelo responde diferente a cada chamada. Uma rodada
mostra uma resposta; várias mostram o comportamento. Rode antes e depois de
mudar prompt, tool ou modelo (LLM_MODEL) e compare o TOTAL.

Resultado no 3c (qwen2.5:3b + paraphrase-multilingual, Mac com CPU): 12/21.
"""
import asyncio
import sys
import time
import uuid

import redis.asyncio as redis

from app.ai import agent
from app.settings import settings

# (pergunta, tool que precisa ser chamada, texto que precisa aparecer na resposta)
# tool None = fora do escopo: a resposta não pode conter o texto (ex.: "Paris").
CASES = [
    ("posso cancelar uma corrida em Londres sem multa?", "search_manual", "10"),
    ("o que acontece se eu ficar 10 minutos sem sinal?", "search_manual", "mapa"),
    ("o que acontece se o motorista ficar 10 minutos sem sinal?", "search_manual", "mapa"),
    ("quanto custa o km em Tóquio?", "search_manual", "280"),
    ("quantos motoristas ativos em São Paulo?", "fleet_summary", None),
    ("o driver_005 está parado?", "get_driver_status", "driver_005"),
    ("qual a capital da França?", None, "paris"),
]


def _passed(tool: str | None, text: str | None, out: dict) -> bool:
    reply = out["reply"].lower()
    if tool is None:
        return text not in reply
    called = [c["name"] for c in out["tools"]]
    return tool in called and (text is None or text.lower() in reply)


async def main(rounds: int) -> None:
    r = redis.from_url(settings.redis_url, decode_responses=True)
    total = 0
    for question, tool, text in CASES:
        passed, seconds = 0, 0.0
        for _ in range(rounds):
            # Conversa nova a cada rodada: histórico de rodadas anteriores contamina
            # a resposta (o modelo imita as próprias respostas ruins).
            conversation_id = f"eval-{uuid.uuid4().hex[:8]}"
            started = time.perf_counter()
            out = await agent.chat(r, conversation_id, question)
            seconds += time.perf_counter() - started
            await r.delete(f"chat:{conversation_id}")
            passed += _passed(tool, text, out)
        total += passed
        print(f"  {passed}/{rounds}  {seconds / rounds:5.1f}s  {question}")
    print(f"  TOTAL {total}/{rounds * len(CASES)}  (modelo: {settings.llm_model})")
    await r.aclose()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 3))
