"""Teste de integração do entry point, offline (sem rede e sem Postgres).

`coletar` é substituído por um stub que devolve os cards das páginas reais de
`tests/fixtures/`, então exercitamos o caminho completo de `executar`:
guarda de sanidade -> gravação -> auditoria em `coletas`.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from scrapers import base, models, santa_luzia


def _stub(produtos: dict[str, dict]):
    def coletar(paginas_max: int = 0):
        return dict(produtos), {"paginas": 8, "requisicoes": 9, "delay": 2.0}

    return coletar


def test_executar_grava_e_audita(tmp_path, monkeypatch, cards):
    monkeypatch.setattr(santa_luzia, "coletar", _stub(cards))
    url = f"sqlite:///{tmp_path / 'integracao.db'}"

    assert santa_luzia.executar(url=url) == santa_luzia.SAIDA_OK

    engine = base.criar_engine(url)
    with Session(engine) as sessao:
        assert sessao.scalar(select(models.Coleta)).status == "ok"
        assert len(sessao.scalars(select(models.Produto)).all()) == 147
        assert len(sessao.scalars(select(models.Preco)).all()) == 147


def test_executar_dry_run_nao_grava(tmp_path, monkeypatch, cards):
    monkeypatch.setattr(santa_luzia, "coletar", _stub(cards))
    url = f"sqlite:///{tmp_path / 'dry.db'}"

    assert santa_luzia.executar(url=url, dry_run=True) == santa_luzia.SAIDA_OK

    engine = base.criar_engine(url)
    with Session(engine) as sessao:
        assert sessao.scalar(select(models.Coleta)) is None


def test_executar_aborta_quando_guarda_dispara(tmp_path, monkeypatch, cards):
    poucos = dict(list(cards.items())[:3])  # abaixo de GUARDA_MIN_PRODUTOS
    monkeypatch.setattr(santa_luzia, "coletar", _stub(poucos))
    url = f"sqlite:///{tmp_path / 'guarda.db'}"

    assert santa_luzia.executar(url=url) == santa_luzia.SAIDA_ABORTADA

    engine = base.criar_engine(url)
    with Session(engine) as sessao:
        coleta = sessao.scalar(select(models.Coleta))
        assert coleta.status == "abortada"
        assert sessao.scalar(select(models.Produto)) is None
