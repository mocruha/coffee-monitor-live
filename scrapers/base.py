"""Conexão com o banco.

Produção é **SQLite** na VPS (`~/.local/share/coffee-monitor/coffee.db`).
A migração do antigo Neon (PostgreSQL) foi executada em 30/11/2026 e a fonte
apagada; não há mais Postgres nem `psycopg` no repo.

Este é o **único** ponto do sistema que conhece a connection string. A URL
nunca é escrita no código: vem da variável de ambiente `DATABASE_URL`
(AGENTS.md §2 e §6).

- VPS: `EnvironmentFile=~/.config/coffee-monitor/env` nas units systemd.
- Local: `.env` (não versionado) ou exportação direta no shell.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine


class ConfiguracaoAusente(RuntimeError):
    """`DATABASE_URL` não foi definida."""


def database_url() -> str:
    """Connection string lida de `DATABASE_URL`, com erro claro se ausente."""
    texto = (os.environ.get("DATABASE_URL") or "").strip()
    if not texto:
        raise ConfiguracaoAusente(
            "DATABASE_URL não definida. Na VPS, ela vem de "
            "~/.config/coffee-monitor/env (EnvironmentFile das units); localmente, "
            "exporte a variável ou use um arquivo .env."
        )
    return texto


def criar_engine(url: str | None = None, echo: bool = False) -> Engine:
    """Engine do SQLAlchemy para a URL dada (ou para `DATABASE_URL`).

    Para SQLite, cada conexão nova recebe os PRAGMAs de concorrência: web
    (leituras) e scraper (escrita diária) compartilham o mesmo arquivo, então
    `journal_mode=WAL` + `busy_timeout` são obrigatórios. `check_same_thread`
    não precisa ser passado: o dialeto pysqlite já o desliga para bancos em
    arquivo, o que permite as threads do waitress.
    """
    destino = (url or "").strip() or database_url()
    engine = create_engine(destino, echo=echo, future=True)
    if destino.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    return engine
