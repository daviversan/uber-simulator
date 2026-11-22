"""Cliente do LLM, compartilhado pelo chat (agent.py) e pelo RAG (rag.py).

Usa o SDK `openai` falando com o Ollama: o endpoint /v1 do Ollama imita a API
da OpenAI, então o mesmo código serviria para a OpenAI de verdade trocando só
LLM_BASE_URL e a chave.
"""
from openai import AsyncOpenAI

from app.settings import settings

client = AsyncOpenAI(
    base_url=settings.llm_base_url,
    # O SDK exige uma chave; o Ollama ignora o valor.
    api_key="ollama",
    # Em CPU, um modelo 3B gera ~5-15 tokens/s: uma resposta com tool calling
    # pode levar dezenas de segundos. O padrão do SDK (10 min) prenderia o
    # usuário tempo demais quando algo trava; 120 s é o teto aceitável.
    timeout=120.0,
    # O padrão são 2 retries. Contra um servidor local lento, repetir só
    # multiplica a espera: o problema raramente é transitório como numa API remota.
    max_retries=1,
)
