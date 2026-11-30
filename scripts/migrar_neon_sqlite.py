#!/usr/bin/env python3
"""Migra os dados do Neon (PostgreSQL) para um arquivo SQLite.

Roda uma vez, do PC, antes do deploy na VPS. A origem nunca vem de argv
(connection string é segredo): é lida de `DATABASE_URL` pelo caminho de sempre
(`scrapers/base.py`). O destino é a URL SQLite do banco novo.

    DATABASE_URL=<url-neon> .venv/bin/python scripts/migrar_neon_sqlite.py \
        --destino sqlite:////home/usuario/.local/share/coffee-monitor/coffee.db

Idempotência por recusa, não por upsert: destino com linhas em `produtos`
aborta sem alterar nada. Copia `produtos`, `precos`, `coletas` nessa ordem
(FK) preservando ids e timestamps numa transação única. Datetimes aware-UTC do
Postgres viram texto naive-UTC no SQLite — exatamente o que os testes já fazem;
`dados._localizar` (`pd.to_datetime(utc=True)`) trata como UTC. Converter aqui
seria erro. Inserir ids explícitos em `INTEGER PRIMARY KEY` faz o SQLite
continuar o autoincremento de `max(id)+1` — não há sequência a ajustar.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402

from scrapers import base, models  # noqa: E402

# Ordem importa: precos referencia produtos.
ORDEM = ("produtos", "precos", "coletas")


def main() -> int:
    parser = argparse.ArgumentParser(description="Copia o Neon para um SQLite novo.")
    parser.add_argument("--destino", required=True,
                        help="URL SQLite do banco de destino (ex.: sqlite:////caminho/coffee.db)")
    args = parser.parse_args()

    if not args.destino.startswith("sqlite"):
        print("o destino precisa ser uma URL sqlite://", file=sys.stderr)
        return 2

    origem = base.criar_engine()  # DATABASE_URL do ambiente = Neon
    destino = base.criar_engine(args.destino)
    models.criar_schema(destino)

    tabelas = {nome: models.Base.metadata.tables[nome] for nome in ORDEM}
    with destino.connect() as con:
        ja_existentes = con.execute(
            select(func.count()).select_from(tabelas["produtos"])
        ).scalar_one()
    if ja_existentes:
        print(
            f"destino não está vazio: {ja_existentes} produto(s) já em {args.destino} "
            "— nada foi alterado",
            file=sys.stderr,
        )
        return 1

    copiadas: dict[str, int] = {}
    with origem.connect() as src, destino.begin() as dst:
        for nome in ORDEM:
            tabela = tabelas[nome]
            rows = [dict(r._mapping) for r in src.execute(select(tabela).order_by(tabela.c.id))]
            if rows:
                dst.execute(tabela.insert(), rows)
            copiadas[nome] = len(rows)

    conferidas: dict[str, int] = {}
    with destino.connect() as con:
        for nome in ORDEM:
            conferidas[nome] = con.execute(
                select(func.count()).select_from(tabelas[nome])
            ).scalar_one()

    # dispose fecha as conexões — garante que o WAL esteja aplicado ao arquivo
    # antes de qualquer `scp`/cópia do banco.
    origem.dispose()
    destino.dispose()

    divergiu = False
    for nome in ORDEM:
        ok = copiadas[nome] == conferidas[nome]
        divergiu = divergiu or not ok
        print(f"{nome:10s} origem={copiadas[nome]:6d} destino={conferidas[nome]:6d} "
              f"{'ok' if ok else 'DIVERGENTE'}")
    if divergiu:
        print("contagens divergem — não use este banco", file=sys.stderr)
        return 1
    print("migração concluída")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
