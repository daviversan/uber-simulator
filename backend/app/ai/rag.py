"""RAG do Manual do Motorista: indexar (texto -> vetores no Postgres) e buscar.

    indexar:  manual.md ──▶ chunks ──▶ embeddings (Ollama) ──▶ manual_chunks (pgvector)
    buscar:   pergunta ──▶ embedding ──▶ ORDER BY distância ──▶ trechos para o prompt

O LLM não conhece as regras inventadas do manual: sem RAG ele inventa uma
resposta plausível; com RAG responde a partir do trecho e cita a seção.
"""
import re
from pathlib import Path
from typing import Any

import redis.asyncio as redis
from sqlalchemy import delete, select

from app.ai.llm import client
from app.db import async_session
from app.models import ManualChunk
from app.settings import settings

MANUAL_PATH = Path(__file__).resolve().parent.parent / "knowledge" / "manual-motorista.md"

# O paraphrase-multilingual só lê 128 tokens (ver `ollama ps`, coluna CONTEXT):
# o que passar disso é cortado em silêncio antes do embedding e fica invisível
# para a busca. 350 caracteres ~ 100 tokens em português, com folga pro título.
MAX_CHUNK_CHARS = 350

# Alguns modelos de embedding foram treinados com prefixos de tarefa (documento
# vs. pergunta) e buscam pior sem eles. O padrão (paraphrase-multilingual) não usa.
# Medido no 3c: com o nomic-embed-text, o prefixo levou o top-1 de 3/6 para 4/6.
_PREFIXES = {"nomic-embed-text": ("search_document: ", "search_query: ")}
DOC_PREFIX, QUERY_PREFIX = _PREFIXES.get(settings.embed_model.split(":")[0], ("", ""))


def _units(paragraph: str) -> list[str]:
    """Desfaz a quebra de linha manual do markdown (~100 colunas): linha que começa
    com "- " é item de lista; qualquer outra continua a frase da linha anterior.
    Sem isso, cortar por linha picotava frases ("London" num chunk, "multa" noutro)."""
    units: list[str] = []
    for line in (l.strip() for l in paragraph.split("\n") if l.strip()):
        if units and not line.startswith("- ") and not units[-1].startswith("- "):
            units[-1] = f"{units[-1]} {line}"
        else:
            units.append(line)
    return units


def _pieces(body: str) -> list[str]:
    """Quebra o texto em pedaços de até MAX_CHUNK_CHARS: parágrafo; se não couber,
    item de lista (ex.: tarifas); se ainda não couber, frase."""
    result = []
    for paragraph in (p.strip() for p in body.split("\n\n") if p.strip()):
        if len(paragraph) <= MAX_CHUNK_CHARS:
            result.append(" ".join(_units(paragraph)) if not paragraph.lstrip().startswith("- ") else paragraph)
            continue
        for unit in _units(paragraph):
            if len(unit) <= MAX_CHUNK_CHARS:
                result.append(unit)
            else:
                result.extend(s.strip() for s in re.split(r"(?<=[.!?])\s+", unit) if s.strip())
    return result


def chunk_manual(text: str) -> list[dict[str, str]]:
    """Chunks de uma seção `##` cada, agrupando pedaços até MAX_CHUNK_CHARS.

    Todo chunk começa com o título da seção: "a multa é de £ 10" sozinho não diz
    de quê; com "Cancelamento" na frente, o embedding carrega o assunto.
    """
    chunks = []
    # O texto antes do primeiro `##` (título e introdução do arquivo) fica de fora.
    for block in re.split(r"^## ", text, flags=re.MULTILINE)[1:]:
        section, _, body = block.partition("\n")
        section = section.strip()
        current = ""
        for piece in _pieces(body):
            if current and len(current) + len(piece) > MAX_CHUNK_CHARS:
                chunks.append({"section": section, "content": current})
                current = ""
            current = f"{current}\n{piece}" if current else piece
        if current:
            chunks.append({"section": section, "content": current})
    return chunks


async def _embed(texts: list[str]) -> list[list[float]]:
    # Uma chamada com todos os textos (lote), não uma por texto: 1 ida ao Ollama em vez de N.
    response = await client.embeddings.create(model=settings.embed_model, input=texts)
    return [item.embedding for item in response.data]


async def index_manual(r: redis.Redis) -> str:
    """Job `index_manual`: recria a tabela manual_chunks a partir do arquivo.

    DELETE + INSERT na mesma transação: quem busca durante o job vê a versão
    antiga inteira (MVCC do Postgres), nunca a tabela vazia ou pela metade.
    `r` não é usado; a assinatura é a mesma de todos os jobs (ver jobs.py).
    """
    chunks = chunk_manual(MANUAL_PATH.read_text(encoding="utf-8"))
    vectors = await _embed([f"{DOC_PREFIX}{c['section']}\n\n{c['content']}" for c in chunks])
    async with async_session() as session, session.begin():
        await session.execute(delete(ManualChunk))
        session.add_all(
            ManualChunk(section=c["section"], content=c["content"], embedding=v)
            for c, v in zip(chunks, vectors)
        )
    return f"{len(chunks)} trechos indexados de {MANUAL_PATH.name}"


async def search(query: str, k: int = 5, max_sections: int = 3) -> list[dict[str, Any]]:
    """Busca "small-to-big": compara a pergunta com os chunks pequenos, mas devolve
    a SEÇÃO inteira de cada chunk encontrado (até max_sections seções distintas).

    Chunk pequeno = embedding preciso (cabe nos 128 tokens do modelo). Mas regras
    relacionadas ficam em chunks separados: "quedas menores que 5 min não têm
    consequência" vinha sem "após 5 min sai do mapa", e o modelo concluía que
    10 min sem sinal não tinha consequência. A seção inteira traz o contexto junto.
    """
    [query_vector] = await _embed([f"{QUERY_PREFIX}{query}"])
    distance = ManualChunk.embedding.cosine_distance(query_vector)
    async with async_session() as session:
        hits = (await session.execute(
            select(ManualChunk.section, distance.label("distance")).order_by(distance).limit(k)
        )).all()
        # Seções distintas, na ordem do melhor chunk de cada uma (0 = mesmo sentido, 2 = oposto).
        best: dict[str, float] = {}
        for section, d in hits:
            best.setdefault(section, d)
        sections = list(best)[:max_sections]
        rows = (await session.execute(
            select(ManualChunk.section, ManualChunk.content)
            .where(ManualChunk.section.in_(sections))
            .order_by(ManualChunk.id)  # ordem de inserção = ordem do texto no manual
        )).all()
    texts: dict[str, list[str]] = {section: [] for section in sections}
    for section, content in rows:
        texts[section].append(content)
    return [
        {"section": section, "content": "\n".join(texts[section]), "distance": round(best[section], 3)}
        for section in sections
    ]
