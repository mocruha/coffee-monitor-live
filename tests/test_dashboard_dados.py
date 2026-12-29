"""Testes da camada de dados do dashboard (Python puro + SQLAlchemy).

O ponto crítico aqui é a variação: com a referência calculada depois do filtro
da coleta mais recente, a coluna viria `None` em todos os produtos — sem erro.
Estes testes também garantem que o dashboard é somente leitura e que os
filtros (incluindo `torras`, `origens` e produto sem peso) se comportam bem.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from dashboard import dados
from scrapers import models, persistencia

PRIMEIRA = datetime(2026, 10, 13, 8, 0, 0, tzinfo=timezone.utc)
SEGUNDA = datetime(2026, 10, 13, 20, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def banco(engine, cards):
    """Banco com duas coletas: um produto cai 20%, outro sobe, o resto fica igual."""
    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, PRIMEIRA)
        sessao.commit()

    urls = list(cards)
    alterados = dict(cards)
    alterados[urls[0]] = {**cards[urls[0]], "preco": round(cards[urls[0]]["preco"] * 0.8, 2)}
    alterados[urls[1]] = {**cards[urls[1]], "preco": round(cards[urls[1]]["preco"] + 5, 2)}

    with Session(engine) as sessao:
        persistencia.persistir(sessao, alterados, SEGUNDA)
        persistencia.registrar_coleta(
            sessao, iniciada_em=SEGUNDA, status="ok", paginas=8,
            requisicoes=9, vistos=147, gravados=147,
        )
    return engine


def test_carregar_produtos_traz_variacao(banco):
    produtos = dados.carregar_produtos(banco)
    assert len(produtos) == 147
    assert sum(1 for p in produtos if p["variacao_pct"] is not None) == 147
    assert all(p["preco_referencia"] is not None for p in produtos)


def test_variacao_tem_os_valores_certos(banco):
    produtos = dados.carregar_produtos(banco)
    quedas = [p for p in produtos if p["variacao_pct"] < 0]
    altas = [p for p in produtos if p["variacao_pct"] > 0]
    assert len(quedas) == 1
    assert len(altas) == 1
    assert quedas[0]["variacao_pct"] == pytest.approx(-20.0, abs=0.1)


def test_variacao_usa_janela_de_sete_dias(engine, cards):
    """Coletas próximas não são a referência: vale a última com pelo menos 7 dias."""
    dia1 = datetime(2026, 10, 1, 20, 0, tzinfo=timezone.utc)
    dia5 = datetime(2026, 10, 5, 20, 0, tzinfo=timezone.utc)
    dia12 = datetime(2026, 10, 12, 20, 0, tzinfo=timezone.utc)
    url = list(cards)[0]
    base = cards[url]["preco"]

    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, dia1)
        sessao.commit()
        persistencia.persistir(sessao, {**cards, url: {**cards[url], "preco": round(base * 1.2, 2)}}, dia5)
        sessao.commit()
        persistencia.persistir(sessao, {**cards, url: {**cards[url], "preco": round(base * 1.5, 2)}}, dia12)
        sessao.commit()
        pid = sessao.query(models.Produto.id).filter_by(url=url).scalar()

    por_id = {p["produto_id"]: p for p in dados.carregar_produtos(engine)}
    linha = por_id[pid]
    assert linha["preco_referencia"] == pytest.approx(base * 1.2, abs=0.01)
    assert linha["variacao_pct"] == pytest.approx(100 * (1.5 / 1.2 - 1), abs=0.01)
    assert linha["referencia_e_primeira"] is False


def test_variacao_fallback_para_a_primeira_aparicao(engine, cards):
    """Café com menos de 7 dias de histórico compara desde que apareceu."""
    dia1 = datetime(2026, 10, 10, 20, 0, tzinfo=timezone.utc)
    dia3 = datetime(2026, 10, 12, 20, 0, tzinfo=timezone.utc)
    url = list(cards)[0]
    base = cards[url]["preco"]

    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, dia1)
        sessao.commit()
        persistencia.persistir(sessao, {**cards, url: {**cards[url], "preco": round(base * 1.1, 2)}}, dia3)
        sessao.commit()
        pid = sessao.query(models.Produto.id).filter_by(url=url).scalar()

    por_id = {p["produto_id"]: p for p in dados.carregar_produtos(engine)}
    linha = por_id[pid]
    assert linha["referencia_e_primeira"] is True
    assert linha["preco_referencia"] == pytest.approx(base, abs=0.01)
    assert linha["variacao_pct"] == pytest.approx(10.0, abs=0.01)


def test_produto_com_uma_coleta_nao_tem_variacao(engine, cards):
    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, PRIMEIRA)
        sessao.commit()
        pid = sessao.query(models.Produto.id).filter_by(url=list(cards)[0]).scalar()

    por_id = {p["produto_id"]: p for p in dados.carregar_produtos(engine)}
    linha = por_id[pid]
    assert linha["preco_referencia"] is None
    assert linha["variacao_pct"] is None


def test_preco_por_kg(banco):
    produtos = dados.carregar_produtos(banco)
    p1000 = next(p for p in produtos if p["peso_g"] == 1000)
    assert p1000["preco_por_kg"] == pytest.approx(p1000["preco"], abs=0.01)
    p250 = next(p for p in produtos if p["peso_g"] == 250)
    assert p250["preco_por_kg"] == pytest.approx(p250["preco"] * 4, abs=0.01)


def test_data_vem_convertida_para_brasilia(banco):
    produtos = dados.carregar_produtos(banco)
    atualizado = produtos[0]["atualizado_em"]
    assert str(atualizado.tzinfo) == "America/Sao_Paulo"
    assert atualizado.hour == SEGUNDA.hour - 3  # 20h UTC -> 17h BRT


def test_dashboard_nao_escreve():
    """Política de somente leitura: o módulo de dados não pode emitir escrita."""
    fonte = (Path(__file__).resolve().parent.parent / "dashboard" / "dados.py").read_text(
        encoding="utf-8"
    )
    proibidos = (
        "session.add", ".commit(", ".flush(", "INSERT INTO", "UPDATE ", "DELETE FROM",
        "DROP ", "TRUNCATE",
    )
    for termo in proibidos:
        assert termo not in fonte, f"o dashboard não deve escrever no banco: {termo!r}"


def test_resumo(banco):
    produtos = dados.carregar_produtos(banco)
    coletas = dados.carregar_coletas(engine=banco)
    res = dados.resumo(produtos, coletas)
    assert res["ativos"] == 147
    assert res["promocoes"] == 9
    assert res["ultimo_status"] == "ok"
    assert res["maior_queda"][1] < 0
    assert res["maior_alta"][1] > 0
    assert res["preco_por_kg_mediano"] > 0


def test_historico_de_um_produto(banco):
    produtos = dados.carregar_produtos(banco)
    historico = dados.carregar_historico(produtos[0]["produto_id"], banco)
    assert len(historico) == 2
    assert historico[0]["data_local"] <= historico[1]["data_local"]


def test_formatar_brl():
    assert dados.formatar_brl(1234.5) == "R$ 1.234,50"
    assert dados.formatar_brl(None) == "—"


def test_formatar_pct_tem_seta():
    assert dados.formatar_pct(-4.87) == "▼ -4,87%"
    assert dados.formatar_pct(12.5) == "▲ +12,50%"
    assert dados.formatar_pct(0) == "0,00%"
    assert dados.formatar_pct(None) == "—"


def test_inativo_aparece_marcado(engine, cards):
    urls = list(cards)
    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, PRIMEIRA)
        sessao.commit()
        persistencia.persistir(sessao, {u: cards[u] for u in urls[1:]}, SEGUNDA)
        sessao.commit()

    produtos = dados.carregar_produtos(engine)
    inativos = [p for p in produtos if not p["ativo"]]
    assert len(inativos) == 1
    assert inativos[0]["ultima_visao"] is not None


def _historico_brt() -> list[dict]:
    """3 dias com coleta às 08h e 20h; o 2º dia tem também coleta atrasada às 21h."""
    entradas = [
        ("2026-10-13T11:00:00+00:00", 1.0),
        ("2026-10-13T23:00:00+00:00", 10.0),
        ("2026-10-14T11:00:00+00:00", 2.0),
        ("2026-10-14T23:00:00+00:00", 20.0),
        ("2026-10-15T00:00:00+00:00", 21.0),
        ("2026-10-15T11:00:00+00:00", 3.0),
        ("2026-10-15T23:00:00+00:00", 30.0),
    ]
    return [
        {"data_local": dados._para_brt(ts), "preco": preco, "em_promocao": False}
        for ts, preco in entradas
    ]


def test_ultima_por_dia_esconde_as_08h():
    h = dados.ultima_por_dia(_historico_brt())
    assert len(h) == 3
    assert [p["data_local"].hour for p in h] == [20, 21, 20]


def test_ultima_por_dia_mantem_coleta_atrasada():
    h = dados.ultima_por_dia(_historico_brt())
    dia_14 = next(p for p in h if p["data_local"].strftime("%Y-%m-%d") == "2026-10-14")
    assert dia_14["preco"] == 21.0


def test_dias_por_produto_conta_dias_distintos(banco, cards):
    dias = dados.dias_por_produto(banco)
    assert len(dias) == 147
    assert set(dias.values()) == {1}  # duas coletas no mesmo dia BRT
    url = list(cards)[0]
    with Session(banco) as sessao:
        pid = sessao.query(models.Produto.id).filter_by(url=url).scalar()
        persistencia.persistir(sessao, {url: cards[url]}, SEGUNDA + timedelta(days=1))
        sessao.commit()
    assert dados.dias_por_produto(banco)[pid] == 2


def test_filtro_nao_esconde_produto_sem_peso(banco):
    produtos = [dict(p) for p in dados.carregar_produtos(banco) if p["ativo"]]
    produtos[0]["peso_g"] = None
    produtos[0]["preco_por_kg"] = None
    alvo = produtos[0]["produto_id"]

    kgs = [p["preco_por_kg"] for p in produtos if p["preco_por_kg"] is not None]
    filtrado = dados.filtrar(produtos, faixa_kg=(min(kgs), max(kgs)))
    assert alvo in {p["produto_id"] for p in filtrado}

    estreitado = dados.filtrar(produtos, faixa_kg=(500.0, 600.0))
    assert alvo in {p["produto_id"] for p in estreitado}


def test_formatar_peso_nulo_nao_vira_nang():
    assert dados.formatar_peso(None) == "peso não informado"
    assert dados.formatar_peso(float("nan")) == "peso não informado"
    assert dados.formatar_peso(250) == "250g"
    assert dados.formatar_peso(1000) == "1kg"
    assert dados.formatar_peso(1500) == "1,5kg"


def test_filtros_peso_marca_torra_e_origem(banco):
    ativos = [p for p in dados.carregar_produtos(banco) if p["ativo"]]
    assert {p["peso_g"] for p in dados.filtrar(ativos, pesos=[250])} == {250}

    marca = next(p["marca"] for p in ativos if p["marca"])
    assert {p["marca"] for p in dados.filtrar(ativos, marcas=[marca])} == {marca}

    torra = next(p["torra"] for p in ativos if p["torra"])
    por_torra = dados.filtrar(ativos, torras=[torra])
    assert por_torra and {p["torra"] for p in por_torra} == {torra}

    origem = next(p["origem"] for p in ativos if p["origem"])
    por_origem = dados.filtrar(ativos, origens=[origem])
    assert por_origem and {p["origem"] for p in por_origem} == {origem}


def test_opcoes_produto_nao_colidem_com_homonimos(banco):
    ativos = [p for p in dados.carregar_produtos(banco) if p["ativo"]]
    opcoes = dados.opcoes_produto(ativos)

    assert len(opcoes) == 147
    rotulos = [rotulo for _, rotulo in opcoes]
    assert len(set(rotulos)) == len(rotulos)

    rituais = [(pid, r) for pid, r in opcoes if r.startswith("Café Rituais Grão 3 Corações")]
    assert len(rituais) == 2
    assert rituais[0][1] != rituais[1][1]


def test_opcoes_produto_mesmo_nome_e_peso_ainda_distingue():
    lista = [
        {"produto_id": 1, "nome": "Café X", "peso_g": 500},
        {"produto_id": 2, "nome": "Café X", "peso_g": 500},
    ]
    opcoes = dados.opcoes_produto(lista)
    assert [pid for pid, _ in opcoes] == [1, 2]
    assert opcoes[0][1] != opcoes[1][1]


def test_pct_sobre_piso_usa_o_historico_completo(banco):
    produtos = dados.carregar_produtos(banco)
    queda = next(p for p in produtos if p["variacao_pct"] < 0)
    assert queda["pct_sobre_piso"] == pytest.approx(0.0)

    alta = next(p for p in produtos if p["variacao_pct"] > 0)
    esperado = 100 * (alta["preco"] / alta["preco_referencia"] - 1)
    assert alta["pct_sobre_piso"] == pytest.approx(esperado, abs=0.01)


def test_piso_nao_sobe_quando_o_preco_sobe(engine, cards):
    alvo = list(cards)[2]
    preco_inicial = cards[alvo]["preco"]
    terceira = datetime(2026, 10, 15, 20, 0, tzinfo=timezone.utc)

    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, PRIMEIRA)
        sessao.commit()
        persistencia.persistir(sessao, {**cards, alvo: {**cards[alvo], "preco": preco_inicial + 10}}, SEGUNDA)
        sessao.commit()
        persistencia.persistir(sessao, {**cards, alvo: {**cards[alvo], "preco": preco_inicial + 20}}, terceira)
        sessao.commit()
        produto_id = sessao.query(models.Produto.id).filter_by(url=alvo).scalar()

    por_id = {p["produto_id"]: p for p in dados.carregar_produtos(engine)}
    linha = por_id[produto_id]
    assert linha["preco_piso"] == pytest.approx(preco_inicial, abs=0.01)
    assert linha["pct_sobre_piso"] == pytest.approx(100 * 20 / preco_inicial, abs=0.01)


def test_cards_separa_quedas_e_altas(banco):
    blocos = dados.cards(dados.carregar_produtos(banco))
    assert len(blocos["quedas"]) == 1 and len(blocos["altas"]) == 1
    assert blocos["quedas"][0]["variacao_pct"] < 0
    assert blocos["altas"][0]["variacao_pct"] > 0
    assert {p["produto_id"] for p in blocos["quedas"]} & {p["produto_id"] for p in blocos["altas"]} == set()


def test_cards_perto_do_piso_ordena_pelo_menor_desvio(banco):
    perto = dados.cards(dados.carregar_produtos(banco))["perto_piso"]
    assert len(perto) == 5
    desvios = [p["pct_sobre_piso"] for p in perto]
    assert desvios == sorted(desvios)
    assert desvios[0] == pytest.approx(0.0)


def test_cards_promocoes_so_com_preco_de_lista(banco):
    promocoes = dados.cards(dados.carregar_produtos(banco))["promocoes"]
    assert len(promocoes) == 9
    assert all(p["em_promocao"] and p["preco_original"] > p["preco"] for p in promocoes)


def test_cards_novidades_usa_a_primeira_aparicao(engine, cards):
    urls = list(cards)
    antiga = datetime(2026, 10, 25, 20, 0, tzinfo=timezone.utc)
    hoje = datetime(2026, 11, 5, 20, 0, tzinfo=timezone.utc)
    veteranos = {u: cards[u] for u in urls[:146]}
    novo = {urls[146]: cards[urls[146]]}
    nome_novo = cards[urls[146]]["nome"]

    with Session(engine) as sessao:
        persistencia.persistir(sessao, veteranos, antiga)
        sessao.commit()
        persistencia.persistir(sessao, {**veteranos, **novo}, hoje)
        sessao.commit()
        persistencia.registrar_coleta(sessao, iniciada_em=hoje, status="ok")

    novidades = dados.cards(dados.carregar_produtos(engine))["novidades"]
    assert len(novidades) == 1
    assert novidades[0]["nome"] == nome_novo
    assert novidades[0]["primeira_visao"].date() == hoje.date()


def test_cards_novidades_janela_de_tres_dias(engine, cards):
    inicio = datetime(2026, 11, 1, 20, 0, tzinfo=timezone.utc)
    hoje = datetime(2026, 11, 5, 20, 0, tzinfo=timezone.utc)

    with Session(engine) as sessao:
        persistencia.persistir(sessao, cards, inicio)
        sessao.commit()
        persistencia.persistir(sessao, cards, hoje)
        sessao.commit()

    produtos = dados.carregar_produtos(engine)
    assert dados.cards(produtos)["novidades"] == []
    assert len(dados.cards(produtos, dias_novos=7)["novidades"]) == len(produtos)


def test_cards_com_lista_vazia_nao_quebra():
    blocos = dados.cards([])
    assert all(isinstance(v, list) and not v for v in blocos.values())


def test_busca_e_texto_literal_nao_regex(banco):
    produtos = dados.carregar_produtos(banco)
    assert dados.filtrar(produtos, busca="(") == []
    assert len(dados.filtrar(produtos, busca="+")) == 2
    assert len(dados.filtrar(produtos, busca="rituais")) == 6
