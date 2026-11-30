"""Testes do painel web (Flask), separados dos testes de camada de dados.

Regressões portadas do app Streamlit (o `AppTest` não existe mais): preço
único não pode derrubar a página; extremo sem variação não pode virar
"0,00%" falso. Mais a mecânica nova: fragmentos `/tabela` e `/evolucao` via
query string, filtros, produto sem peso, `/health` e plotly.js servido local.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from dashboard import dados
from scrapers import persistencia


@pytest.fixture
def banco(engine, cards):
    """Duas coletas, para a variação existir (senão a tabela fica com '—').

    Só um preço muda (cai 20%): alta não existe, e é exatamente isso que o
    teste dos KPIs de extremo precisa para provar que "—" substitui o "0,00%".
    """
    primeira = datetime(2026, 10, 13, 8, 0, tzinfo=timezone.utc)
    segunda = datetime(2026, 10, 13, 20, 0, tzinfo=timezone.utc)
    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, primeira)
        sessao.commit()
        urls = list(cards)
        alterados = {**cards, urls[0]: {**cards[urls[0]], "preco": round(cards[urls[0]]["preco"] * 0.8, 2)}}
        persistencia.persistir(sessao, alterados, segunda)
        persistencia.registrar_coleta(sessao, iniciada_em=segunda, status="ok",
                                      paginas=8, requisicoes=9, vistos=51, gravados=51)
    return engine


def _historico_fake(dias: int = 5) -> pd.DataFrame:
    """Histórico mínimo para a evolução renderizar sem tocar no banco."""
    base = pd.Timestamp("2026-10-13 20:00", tz="UTC")
    datas = [base - pd.Timedelta(days=i) for i in range(dias)]
    return pd.DataFrame({
        "data_coleta": datas,
        "preco": [80.0 + i for i in range(dias)],
        "preco_original": [None] * dias,
        "em_promocao": [False] * dias,
        "data_local": [d.tz_convert("America/Sao_Paulo") for d in datas],
    })


def _client(monkeypatch, produtos: pd.DataFrame, coletas: pd.DataFrame):
    """Client Flask com os carregadores injetados (sem tocar no banco)."""
    historico = _historico_fake()
    monkeypatch.setattr(dados, "carregar_produtos", lambda *a, **k: produtos)
    monkeypatch.setattr(dados, "carregar_coletas", lambda *a, **k: coletas)
    monkeypatch.setattr(dados, "carregar_historico", lambda *a, **k: historico)
    from dashboard.app import app

    app.config["TESTING"] = True
    return app.test_client()


def _kpi_valor(pagina: str, kpi: str) -> str:
    trecho = pagina.split(f'data-kpi="{kpi}"')[1].split("data-kpi=")[0]
    return re.search(r'kpi-valor[^>]*>([^<]*)<', trecho).group(1)


def test_preco_unico_nao_derruba_a_pagina(banco, monkeypatch):
    """Porte do slider degenerado: min == max desliga a faixa, não a página."""
    produtos = dados.carregar_produtos(banco).copy()
    produtos["preco"] = 82.0
    produtos["preco_por_kg"] = 328.0
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    assert cliente.get("/").status_code == 200
    r = cliente.get("/tabela?preco_min=82&preco_max=82")
    assert r.status_code == 200
    # 1 cabeçalho + os 51 produtos: a faixa de valor único não filtrou nada
    assert r.text.count("<tr") == 52
    assert "51 de 51 ativos" in r.text


def test_metricas_mostram_queda_e_alta(banco, monkeypatch):
    """Maior queda com seta; maior alta inexistente não pode virar "0,00%".

    O fixture tem queda e produtos inalterados (variação 0,00%): a alta vira "—".
    """
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    assert _kpi_valor(pagina, "maior_queda").startswith("▼")
    assert _kpi_valor(pagina, "maior_queda") == "▼ -20,00%"
    # o fixture tem queda e produtos inalterados (variação 0,00%): alta vira "—"
    assert _kpi_valor(pagina, "maior_alta") == "—"


def test_filtro_promocao(banco, monkeypatch):
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    assert int((produtos["ativo"] & produtos["em_promocao"]).sum()) == 2, \
        "o snapshot real tem 2 promoções — se isso mudou, ajuste a expectativa"
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get("/tabela?promo=1")
    assert r.status_code == 200
    assert r.text.count("<tr") == 3  # cabeçalho + 2 promocionais
    assert "2 de 51 ativos" in r.text


def test_evolucao_granularidade_semana(banco, monkeypatch):
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    pid = int(produtos["produto_id"].iloc[0])
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get(f"/evolucao?produto_id={pid}&granularidade=Semana")
    assert r.status_code == 200
    assert 'id="grafico-evolucao"' in r.text
    assert "Plotly.newPlot" in r.text


def test_produto_sem_peso_so_metrica_pacote(banco, monkeypatch):
    produtos = dados.carregar_produtos(banco).copy()
    pid = int(produtos["produto_id"].iloc[0])
    produtos.loc[produtos["produto_id"] == pid, ["peso_g", "preco_por_kg"]] = None
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get(f"/evolucao?produto_id={pid}&metrica=kg")
    assert r.status_code == 200
    assert "só o preço do pacote" in r.text
    assert 'value="kg"' not in r.text  # a opção nem existe sem peso
    assert 'id="grafico-evolucao"' in r.text  # metrica=kg caiu no pacote


def test_busca_e_texto_literal(banco, monkeypatch):
    """'(' é busca literal, não regex: não pode derrubar o fragmento."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    vazio = cliente.get("/tabela", query_string={"busca": "("})
    assert vazio.status_code == 200
    assert "Nenhum produto no filtro atual." in vazio.text
    assert vazio.text.count("<tr") == 1  # só o cabeçalho

    alvo = produtos["nome"].iloc[0].split()[0]
    r = cliente.get("/tabela", query_string={"busca": alvo})
    assert r.status_code == 200
    assert r.text.count("<tr") >= 2  # cabeçalho + pelo menos o próprio


def test_banco_sem_schema_mostra_aviso_nao_traceback(tmp_path, monkeypatch):
    """Arquivo SQLite novo (sem tabelas): página com mensagem curta do driver."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'vazio.db'}")
    from dashboard.app import app

    pagina = app.test_client().get("/").text
    assert "Não consegui ler o banco" in pagina
    assert "no such table" in pagina
    assert "sqlalche.me" not in pagina  # o dump do SQLAlchemy não vaza na tela


def test_health_e_plotly_local():
    from dashboard.app import app

    cliente = app.test_client()
    assert cliente.get("/health").text == "ok"
    r = cliente.get("/static/plotly.min.js")
    assert r.status_code == 200
    assert r.mimetype == "application/javascript"
    assert r.headers["Cache-Control"].startswith("public, max-age=86400")
    assert len(r.get_data()) > 100_000
