"""Testes do gerador de site estático (`dashboard.gerar`)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from dashboard import gerar
from scrapers import persistencia


def test_gerar_site_cria_artefatos_e_historicos(engine, cards, tmp_path):
    dia1 = datetime(2026, 10, 1, 11, 0, tzinfo=timezone.utc)
    dia2 = datetime(2026, 10, 10, 11, 0, tzinfo=timezone.utc)
    urls = list(cards)
    alterados = dict(cards)
    alterados[urls[0]] = {**cards[urls[0]], "preco": round(cards[urls[0]]["preco"] * 0.85, 2)}

    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, dia1)
        sessao.commit()
        persistencia.persistir(sessao, alterados, dia2)
        persistencia.registrar_coleta(
            sessao, iniciada_em=dia2, status="ok", paginas=7,
            requisicoes=8, vistos=147, gravados=147,
        )

    site_dir = tmp_path / "site"
    destino = gerar.gerar_site(engine, site_dir)
    assert destino == site_dir.resolve()

    for arquivo in ("index.html", "style.css", "app.js", "favicon.svg", "chart.umd.min.js", "health", "catalogo.json"):
        assert (site_dir / arquivo).exists(), arquivo

    html = (site_dir / "index.html").read_text(encoding="utf-8")
    assert "{{ASSET_V}}" not in html
    assert "chart.umd.min.js" in html
    assert (site_dir / "health").read_text(encoding="utf-8").strip() == "ok"

    catalogo = json.loads((site_dir / "catalogo.json").read_text(encoding="utf-8"))
    assert catalogo["status"]["ok"] is True
    assert catalogo["resumo"]["ativos"] == 147
    assert catalogo["resumo"]["promocoes"] == 9
    assert len(catalogo["produtos"]) == 147
    assert catalogo["resumo"]["maior_queda"][1] == -15.0
    assert any(p["origem"] for p in catalogo["produtos"])
    assert any(p["torra"] for p in catalogo["produtos"])

    historicos = list((site_dir / "historico").glob("*.json"))
    assert len(historicos) == 147
    amostra = json.loads(historicos[0].read_text(encoding="utf-8"))
    assert len(amostra["pontos"]) == 2
    assert set(amostra["pontos"][0]) == {"d", "p", "pr"}


def test_gerar_site_regeracao_atomica_sem_sobra(engine, cards, tmp_path):
    dia1 = datetime(2026, 10, 1, 11, 0, tzinfo=timezone.utc)
    dia2 = dia1 + timedelta(days=2)
    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, dia1)
        sessao.commit()
        persistencia.persistir(sessao, cards, dia2)
        persistencia.registrar_coleta(sessao, iniciada_em=dia2, status="ok")

    site_dir = tmp_path / "site"
    gerar.gerar_site(engine, site_dir)
    gerar.gerar_site(engine, site_dir)

    sobras = [p.name for p in tmp_path.iterdir() if p.name.startswith(".site.")]
    assert sobras == []
    assert (site_dir / "index.html").exists()


def test_gerar_site_banco_vazio(engine, tmp_path):
    site_dir = tmp_path / "site"
    gerar.gerar_site(engine, site_dir)

    catalogo = json.loads((site_dir / "catalogo.json").read_text(encoding="utf-8"))
    assert catalogo["status"]["vazio"] is True
    assert catalogo["produtos"] == []
    assert list((site_dir / "historico").glob("*.json")) == []
