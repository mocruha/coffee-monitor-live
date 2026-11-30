"""Conexão com o banco.

Produção é **SQLite** na VPS (`~/.local/share/coffee-monitor/coffee.db`);
Postgres/`psycopg` só aparece no script de migração do Neon
(`scripts/migrar_neon_sqlite.py`), que roda uma vez.

Este é o **único** ponto do sistema que conhece a connection string. A URL
nunca é escrita no código: vem da variável de ambiente `DATABASE_URL`
(AGENTS.md §2 e §6).

- VPS: `EnvironmentFile=~/.config/coffee-monitor/env` nas units systemd.
- Local: `.env` (não versionado) ou exportação direta no shell.

Para Postgres, a URL vem como `postgresql://...`; aqui ela é normalizada para
o dialeto do SQLAlchemy (`postgresql+psycopg://`) e recebe `sslmode=require`
quando o host não é local. URLs `sqlite://` passam intactas.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url

HOSTS_LOCAIS = {"", "localhost", "127.0.0.1", "::1"}


class ConfiguracaoAusente(RuntimeError):
    """`DATABASE_URL` não foi definida."""


def normalizar_url(url: str | None) -> str:
    """Normaliza a connection string para o SQLAlchemy/psycopg, com TLS em host remoto.

    - `postgres://` e `postgresql://` viram `postgresql+psycopg://`;
    - hosts remotos ganham `sslmode=require` se ainda não tiverem;
    - qualquer outra URL (ex.: `sqlite:///...` em testes) passa sem alteração.
    """
    texto = (url or "").strip()
    if not texto:
        raise ConfiguracaoAusente(
            "DATABASE_URL não definida. Na VPS, ela vem de "
            "~/.config/coffee-monitor/env (EnvironmentFile das units); localmente, "
            "exporte a variável ou use um arquivo .env."
        )

    if texto.startswith("postgres://"):
        texto = "postgresql+psycopg://" + texto[len("postgres://"):]
    elif texto.startswith("postgresql://"):
        texto = "postgresql+psycopg://" + texto[len("postgresql://"):]

    if not texto.startswith("postgresql+psycopg://"):
        return texto  # sqlite:// etc. — não é Postgres, não mexe

    if "sslmode=" in texto:
        return texto
    if (make_url(texto).host or "") in HOSTS_LOCAIS:
        return texto
    separador = "&" if "?" in texto else "?"
    return f"{texto}{separador}sslmode=require"


def database_url() -> str:
    """Connection string normalizada, lida de `DATABASE_URL`."""
    return normalizar_url(os.environ.get("DATABASE_URL"))


def criar_engine(url: str | None = None, echo: bool = False) -> Engine:
    """Engine do SQLAlchemy para a URL dada (ou para `DATABASE_URL`).

    `pool_pre_ping` porque conexões ociosas podem morrer (Neon suspende; em
    produção é SQLite, onde o ping é barato e inofensivo).

    Para SQLite, cada conexão nova recebe os PRAGMAs de concorrência: web
    (leituras) e scraper (escrita diária) compartilham o mesmo arquivo, então
    `journal_mode=WAL` + `busy_timeout` são obrigatórios. `check_same_thread`
    não precisa ser passado: o dialeto pysqlite já o desliga para bancos em
    arquivo, o que permite as threads do waitress.
    """
    destino = normalizar_url(url) if url else database_url()
    engine = create_engine(destino, echo=echo, future=True, pool_pre_ping=True)
    if destino.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    return engine
