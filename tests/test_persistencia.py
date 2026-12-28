"""Testes de persistência e da guarda de sanidade.

Tudo roda offline: as páginas vêm de `tests/fixtures/` e o banco é o fixture
`engine` (SQLite temporário por teste — ver `tests/conftest.py`).

A antiga cobertura do lock em arquivo foi removida junto com o próprio lock:
em produção a exclusão mútua é a unit `oneshot` do systemd (AGENTS.md §7.3).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from conftest import PESOS_CONHECIDOS
from sqlalchemy import func, inspect, select, text
from sqlalchemy.orm import Session

from scrapers import models, persistencia

MOMENTO = datetime(2026, 10, 13, 12, 0, 0, tzinfo=timezone.utc)


def _utc(valor: datetime) -> datetime:
    """Normaliza para UTC: o SQLite devolve naive, o Postgres devolve aware."""
    return valor.replace(tzinfo=timezone.utc) if valor.tzinfo is None else valor.astimezone(timezone.utc)


def contar(session: Session, modelo) -> int:
    return session.scalar(select(func.count()).select_from(modelo)) or 0


# --------------------------------------------------------------------------
# schema: coluna nova em banco que já existe
# --------------------------------------------------------------------------

def test_criar_schema_adiciona_origem_em_banco_antigo(engine):
    """O banco da VPS foi criado sem `origem`: create_all não altera tabela, o ALTER sim."""
    with engine.begin() as conexao:
        conexao.execute(text("ALTER TABLE produtos DROP COLUMN origem"))

    models.criar_schema(engine)

    with engine.begin() as conexao:
        colunas = {c["name"] for c in inspect(conexao).get_columns("produtos")}
    assert "origem" in colunas


def test_origem_e_marca_gravadas(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    com_origem = session.scalar(
        select(func.count()).select_from(models.Produto).where(models.Produto.origem.isnot(None))
    )
    assert com_origem == 143  # 4 produtos não têm Origem no catálogo

    santo_grao = session.scalar(
        select(models.Produto).where(
            models.Produto.url == "https://www.santaluzia.com.br/------500-720348/p"
        )
    )
    assert santo_grao.marca == "Santo Grão"
    assert santo_grao.origem == "Brasil"
    assert santo_grao.torra == "média"


# --------------------------------------------------------------------------
# persistir
# --------------------------------------------------------------------------

def test_primeira_gravacao(session, cards):
    resultado = persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    assert resultado == {"novos": 147, "atualizados": 0, "inativos": 0}
    assert contar(session, models.Produto) == 147
    assert contar(session, models.Preco) == 147

    produto = session.scalar(select(models.Produto).limit(1))
    assert produto.ativo is True
    assert _utc(produto.ultima_visao) == MOMENTO
    assert produto.peso_g in PESOS_CONHECIDOS


def test_segunda_gravacao_nao_duplica_produto(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    depois = MOMENTO + timedelta(hours=12)
    resultado = persistencia.persistir(session, cards, depois)
    session.commit()

    assert resultado == {"novos": 0, "atualizados": 147, "inativos": 0}
    assert contar(session, models.Produto) == 147, "URL é chave única"
    assert contar(session, models.Preco) == 294, "um snapshot por produto por coleta"


def test_produto_ausente_vira_inativo_e_mantem_historico(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    faltando = next(iter(cards))
    restantes = {u: c for u, c in cards.items() if u != faltando}
    resultado = persistencia.persistir(session, restantes, MOMENTO + timedelta(hours=12))
    session.commit()

    assert resultado["inativos"] == 1
    ausente = session.scalar(select(models.Produto).where(models.Produto.url == faltando))
    assert ausente.ativo is False
    assert ausente.precos, "o histórico do produto que saiu da listagem é preservado"

    # e se o produto voltar, ele é reativado
    persistencia.persistir(session, cards, MOMENTO + timedelta(hours=24))
    session.commit()
    session.refresh(ausente)
    assert ausente.ativo is True


def test_promocao_gravada(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    promos = session.scalars(select(models.Preco).where(models.Preco.em_promocao.is_(True))).all()
    assert len(promos) == 9
    for preco in promos:
        assert preco.preco_original > preco.preco


# --------------------------------------------------------------------------
# guarda de sanidade
# --------------------------------------------------------------------------

def test_guarda_aborta_com_poucos_produtos(session, cards):
    poucos = dict(list(cards.items())[:3])
    with pytest.raises(persistencia.GuardaViolada, match="produtos válidos"):
        persistencia.aplicar_guarda(poucos, sem_preco=[], produtos_vistos=3, session=session)


def test_guarda_aborta_em_queda_brusca(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()  # 147 produtos ativos

    quarta_parte = dict(list(cards.items())[:12])  # 12/147 = queda de 92%
    with pytest.raises(persistencia.GuardaViolada, match="queda"):
        persistencia.aplicar_guarda(quarta_parte, sem_preco=[], produtos_vistos=12, session=session)


def test_guarda_aceita_variacao_pequena(session, cards):
    persistencia.persistir(session, cards, MOMENTO)
    session.commit()

    quase_todos = dict(list(cards.items())[:130])  # queda de 12%
    persistencia.aplicar_guarda(quase_todos, sem_preco=[], produtos_vistos=130, session=session)


def test_guarda_aborta_quando_muitos_cards_sem_preco(session, cards):
    with pytest.raises(persistencia.GuardaViolada, match="sem preço"):
        persistencia.aplicar_guarda(
            dict(list(cards.items())[:10]), sem_preco=["a", "b"], produtos_vistos=12, session=session
        )


def test_separar_validos(cards):
    com_problema = dict(cards)
    url_quebrada = next(iter(com_problema))
    com_problema[url_quebrada] = {**com_problema[url_quebrada], "preco": None}

    validos, sem_preco = persistencia.separar_validos(com_problema)
    assert len(validos) == 146
    assert len(sem_preco) == 1


# --------------------------------------------------------------------------
# auditoria
# --------------------------------------------------------------------------

def test_registrar_coleta(session):
    persistencia.registrar_coleta(
        session, iniciada_em=MOMENTO, status="ok", paginas=8, requisicoes=9,
        vistos=51, gravados=51,
    )
    coleta = session.scalar(select(models.Coleta))
    assert coleta.status == "ok"
    assert coleta.itens_gravados == 51
    assert coleta.finalizada_em is not None
