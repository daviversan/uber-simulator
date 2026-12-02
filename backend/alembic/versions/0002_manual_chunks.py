"""manual_chunks: trechos do Manual do Motorista com embedding (RAG)

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-22
"""
import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A extensão vem na imagem pgvector/pgvector; aqui só é ativada neste banco.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "manual_chunks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("section", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        # 768 = dimensão do paraphrase-multilingual (e do nomic-embed-text). Outro modelo de embedding com outra
        # dimensão exige nova migration (e reindexar o manual).
        sa.Column("embedding", Vector(768), nullable=False),
    )
    # Sem índice vetorial (HNSW/IVFFlat) de propósito: com dezenas de linhas o
    # scan sequencial é exato e leva microssegundos. Índice vale a partir de milhares.


def downgrade() -> None:
    op.drop_table("manual_chunks")
    op.execute("DROP EXTENSION IF EXISTS vector")
