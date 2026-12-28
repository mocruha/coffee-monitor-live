"""Testes do painel web (Flask), separados dos testes de camada de dados.

Regressões portadas do app Streamlit (o `AppTest` não existe mais): preço
único não pode derrubar a página; extremo sem variação não pode virar
"0,00%" falso. Mais a mecânica nova: fragmentos `/tabela` e `/evolucao` via
query string, filtros, produto sem peso, `/health` e plotly.js servido local.
"""

from __future__ import annotations

import os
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
                                      paginas=8, requisicoes=9, vistos=147, gravados=147)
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
    monkeypatch.setattr(dados, "dias_por_produto",
                        lambda *a, **k: {int(p): 5 for p in produtos["produto_id"]})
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
    # 1 cabeçalho + os 147 produtos: a faixa de valor único não filtrou nada
    assert r.text.count("<tr") == 148
    assert "147 de 147 ativos" in r.text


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
    assert int((produtos["ativo"] & produtos["em_promocao"]).sum()) == 9, \
        "o snapshot real tem 9 promoções — se isso mudou, ajuste a expectativa"
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get("/tabela?promo=1")
    assert r.status_code == 200
    assert r.text.count("<tr") == 10  # cabeçalho + 9 promocionais
    assert "9 de 147 ativos" in r.text


def test_evolucao_granularidade_semana(banco, monkeypatch):
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    pid = int(produtos["produto_id"].iloc[0])
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get(f"/evolucao?produto_id={pid}&granularidade=Semana")
    assert r.status_code == 200
    assert 'id="grafico-evolucao"' in r.text
    assert "Plotly.newPlot" in r.text
    # o piso histórico é a resposta visual a "compro agora?"
    assert "piso hist" in r.text  # JSON do Plotly escapa o acento (\u00f3)
    # sem modebar (que surge no hover e muda de lugar) e sem zoom pela rodinha
    assert '"displayModeBar": false' in r.text
    assert '"scrollZoom": false' in r.text


def test_grafico_ja_vem_com_classe_js_plotly_plot(banco, monkeypatch):
    """O htmx reaplica `class` do HTML da resposta (`attributesToSettle`) depois
    de rodar o script do swap: sem `js-plotly-plot` no markup, o settle apaga a
    classe que o Plotly adiciona e o CSS joga as camadas SVG (piso, eixos) para
    fora do gráfico. Regressão vista no navegador em dez/2026.
    """
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    pid = int(produtos["produto_id"].iloc[0])
    cliente = _client(monkeypatch, produtos, coletas)

    for url in ("/", f"/evolucao?produto_id={pid}", "/tabela"):
        html = cliente.get(url).text
        tag = re.search(r'<div id="grafico-evolucao"[^>]*>', html)
        assert tag, url
        assert "js-plotly-plot" in tag.group(0), url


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


def test_evolucao_preseleciona_o_maior_movimento(banco, monkeypatch):
    """Carga inicial abre no café de maior |variação| — a seção não nasce vazia."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pid = int(produtos.loc[produtos["variacao_pct"].abs().idxmax(), "produto_id"])

    # id inválido (link velho/compartilhado) cai no mesmo padrão, não em "Selecione"
    for url in ("/", "/evolucao?produto_id=999999"):
        secao = cliente.get(url).text.split('<section id="evolucao"')[1]
        assert f'<option value="{pid}" selected>' in secao
        assert '<option value=""' not in secao
        assert 'id="grafico-evolucao"' in secao
        assert "Selecione um produto" not in secao


def test_evolucao_esconde_cafe_sem_historico(banco, monkeypatch):
    """Sem patch de dias: o fixture tem 1 dia BRT por produto -> ninguém plotável."""
    monkeypatch.setenv("DATABASE_URL", str(banco.url))
    from dashboard.app import app
    app.config["TESTING"] = True
    cliente = app.test_client()
    pid = int(dados.carregar_produtos(banco)["produto_id"].iloc[0])
    r = cliente.get(f"/evolucao?produto_id={pid}")
    secao = r.text.split('<section id="evolucao"')[1]
    assert f'<option value="{pid}"' not in secao
    assert '<option value="" selected>Selecione</option>' in secao
    assert "não aparecem na seleção" in secao
    assert "grafico-evolucao" not in secao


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


# --- Polimento visual/UX (nov/2026): tabela escaneável, cards acionáveis,
#     filtros com feedback, URL compartilhável ---

def test_tabela_tem_link_da_loja_e_sem_coluna_coleta(banco, monkeypatch, cards):
    """1ª coluna vira link da loja e gatilho de evolução; a data repetida sai."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get("/tabela")
    assert r.status_code == 200
    alvo = re.search(
        r'<td class="produto"><a href="(https://www\.santaluzia\.com\.br/[^"]+)"'
        r' target="_blank" rel="noopener">[^<]+</a>'
        r'<button type="button" class="ver-evolucao" data-produto="\d+"', r.text)
    assert alvo, "linha da tabela sem link da loja + botão de evolução"
    assert alvo.group(1) in cards  # URL absoluta da chave do produto, sem rastreio
    assert ">Coleta<" not in r.text  # a coluna saiu do cabeçalho
    # o dado continua visível: caption com a coleta mais recente do conjunto
    assert "Preços da coleta de " in r.text


def test_kpi_extremo_mostra_nome_do_produto(banco, monkeypatch):
    """Maior queda informa QUAL produto caiu — sem o nome o KPI é curiosidade."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    nome = produtos.loc[produtos["variacao_pct"].idxmin(), "nome"]
    trecho = pagina.split('data-kpi="maior_queda"')[1].split("data-kpi=")[0]
    assert f'class="kpi-nome">{nome}</span>' in trecho
    # maior alta não existe no fixture → "—" sem nome órfão
    trecho_alta = pagina.split('data-kpi="maior_alta"')[1].split("data-kpi=")[0]
    assert "kpi-nome" not in trecho_alta


def test_filtros_vindos_da_url_repopulam_o_form(banco, monkeypatch):
    """F5/link compartilhado: o form mostra o que a query string aplica."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get("/", query_string={"marca": "Orfeu", "promo": "1", "busca": "café"})
    assert r.status_code == 200
    assert re.search(r'name="busca"[^>]+value="café"', r.text)
    assert re.search(r'name="marca" value="Orfeu"\s+checked', r.text)
    assert re.search(r'name="promo" value="1"\s+checked', r.text)


def test_fragmento_sincroniza_url(banco, monkeypatch):
    """HX-Push-Url no fragmento: filtro vira histórico navegável (htmx 2 lê o header)."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    assert cliente.get("/tabela?promo=1").headers["HX-Push-Url"] == "/?promo=1"
    pid = int(produtos["produto_id"].iloc[0])
    assert cliente.get(f"/evolucao?produto_id={pid}").headers["HX-Push-Url"] == f"/?produto_id={pid}"
    # sem args, a URL canônica é a raiz (não "/?")
    assert cliente.get("/tabela").headers["HX-Push-Url"] == "/"


def test_card_de_promocao_tem_badge_e_link(banco, monkeypatch):
    """Cards viram itens estruturados com link; o card "Última coleta" saiu."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    assert "Promoções ativas (9)" in pagina
    assert re.search(r'<span class="badge-promo">\d+% off</span>', pagina)
    assert re.search(r'<a href="https://www\.santaluzia\.com\.br/[^"]+" target="_blank" '
                     r'rel="noopener" class="item-nome">', pagina)
    assert "<h3>Última coleta</h3>" not in pagina


# --- Revisão estética/UX (dez/2026): piso legível, faixa invertida, KPI
#     explicado sem hover, ordenação única, status em linguagem de usuário ---

def test_kpi_sem_extremo_explica_o_travessao(banco, monkeypatch):
    """"—" não pode ser um mistério: o motivo que só existia no `title` fica visível."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    trecho = pagina.split('data-kpi="maior_alta"')[1].split("data-kpi=")[0]
    assert 'class="kpi-ajuda"' in trecho
    assert "Nenhum preço subiu" in trecho
    # o nome do produto continua no seu próprio canal (kpi-nome) quando há valor
    assert "kpi-nome" not in trecho


def test_tabela_diz_no_piso_em_vez_de_zero_por_cento(banco, monkeypatch):
    """Estar no menor preço já registrado é "no piso", não "+0,00%" (que parece medição)."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    r = cliente.get("/tabela")

    assert r.text.count(">no piso<") == 147  # todos no piso: uma queda e 146 inalterados
    assert "+0,00%" not in r.text
    assert "Preço de referência" in r.text
    # no fixture os cafés têm 2 coletas no mesmo dia: a referência é a primeira aparição
    assert "Variação desde a primeira aparição" in r.text


def test_faixa_invertida_avisa_em_vez_de_culpar_os_dados(banco, monkeypatch):
    """min > max esvazia a tabela; a mensagem precisa apontar o formulário."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)

    r = cliente.get("/tabela?preco_min=200&preco_max=100")
    assert "Faixa de preço invertida" in r.text
    assert "Nenhum produto no filtro atual." in r.text


def test_ordenacao_so_pelo_cabecalho(banco, monkeypatch):
    """Um mecanismo só: os cabeçalhos ordenam; o select/radios duplicados saíram."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    r = cliente.get("/tabela")

    assert 'name="ordenar"' not in r.text
    assert "clique no cabeçalho" in r.text


def test_status_fala_com_quem_visita_e_nao_com_quem_opera(banco, monkeypatch):
    """Data absoluta + distância; nada de "VPS" ou comando de journalctl na página pública."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    assert "(VPS)" not in pagina
    assert "journalctl" not in pagina
    assert "Coleta diária às 8h" not in pagina
    assert "há " in pagina or "agora" in pagina


def test_card_vazio_preenche_a_fileira(banco, monkeypatch):
    """Card sem itens mantém a altura da grade (sem buraco) e ganha o estilo propio."""
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    cliente = _client(monkeypatch, produtos, coletas)
    pagina = cliente.get("/").text

    # o fixture tem queda e não tem alta: só "Maiores altas" é vazio
    assert re.search(r'<div class="card card-vazio">\s*<h3>Maiores altas</h3>', pagina)
    assert re.search(r'<div class="card">\s*<h3>Maiores quedas</h3>', pagina)


# --- Memória do processo: engine do painel é único e não abre conexão por consulta ---

def test_rotas_reutilizam_engine_e_nao_crescem_fds(banco, monkeypatch):
    """Cada consulta reutiliza o mesmo Engine (antes abria conexão SQLite por
    chamada e acumulava FDs/RSS com o uptime)."""
    from scrapers import base

    chamadas = []
    original = base.criar_engine

    def contar(*args, **kwargs):
        chamadas.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(base, "criar_engine", contar)
    monkeypatch.setenv("DATABASE_URL", str(banco.url))
    from dashboard.app import app

    app.config["TESTING"] = True
    cliente = app.test_client()
    assert cliente.get("/").status_code == 200
    assert len(chamadas) == 1

    def fds_do_banco() -> int:
        alvo = banco.url.database
        total = 0
        for fd in os.listdir("/proc/self/fd"):
            try:
                if os.readlink(f"/proc/self/fd/{fd}") == alvo:
                    total += 1
            except OSError:
                continue
        return total

    antes = fds_do_banco()
    for _ in range(20):
        assert cliente.get("/").status_code == 200
        assert cliente.get("/tabela").status_code == 200
        assert cliente.get("/evolucao").status_code == 200

    assert len(chamadas) == 1
    assert fds_do_banco() <= antes
