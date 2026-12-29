"""Testes do parsing da listagem (AGENTS.md §4).

Os testes de fixture rodam OFFLINE contra o HTML real salvo em
`tests/fixtures/` (8 páginas da categoria "Café em grãos", capturadas em
13/10/2026: 7 páginas de produtos + a 8ª vazia). Eles servem como alarme de
mudança de layout: se a Santa Luzia mudar o HTML dos cards, estes testes quebram
antes de o histórico ser envenenado.

O teste de rede (`test_listagem_ao_vivo`) fica desligado por padrão; rode com
CAFE_LIVE=1 para validar contra o site de verdade.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from conftest import FIXTURES, PESOS_CONHECIDOS, ler_fixture
from scrapers import config
from scrapers import extractors as ex


@pytest.fixture(scope="session")
def esperado() -> dict[str, dict]:
    return json.loads((FIXTURES / "esperado_51.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# parse_titulo: casos reais que quebraram o regex original do AGENTS.md
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "titulo, nome_esperado, peso_esperado",
    [
        # caso do AGENTS.md, que sempre funcionou
        ("Café Santa Luzia Torra Média - 250g", "Café Santa Luzia Torra Média", 250),
        # travessão unicode em vez de hífen
        ("Café Coletânea Torra Clara em Grãos Bravo – 250g", "Café Coletânea Torra Clara em Grãos Bravo", 250),
        # sem separador nenhum
        ("Café em Grãos Acaiá Guaspari 250g", "Café em Grãos Acaiá Guaspari", 250),
        # sem separador + kg
        ("Café Torrado em Grãos Luvizotto 1kg", "Café Torrado em Grãos Luvizotto", 1000),
        # número no meio do nome (o "1" do nanolote NÃO é o peso)
        ("Café Em Grãos Nanolote Orgânico Catiguá 1 Lobo do Serrote 250g",
         "Café Em Grãos Nanolote Orgânico Catiguá 1 Lobo do Serrote", 250),
        # espaço duplo antes do separador
        ("Café Rituais Grão 3 Corações  - 500g", "Café Rituais Grão 3 Corações", 500),
        # espaço duplo depois de "Café" (o parser normaliza para um espaço só)
        ("Café  Grão Intenso Fazenda Floresta - 1kg", "Café Grão Intenso Fazenda Floresta", 1000),
        # peso fora do padrão 250/500/1000
        ("Café Rapadura Silvia Magalhães Cafés 150g", "Café Rapadura Silvia Magalhães Cafés", 150),
        # nome com travessão no meio (não pode confundir o parser)
        ("Café Latitude 13 Grãos BLend Chapada Diamantina 500g",
         "Café Latitude 13 Grãos BLend Chapada Diamantina", 500),
    ],
)
def test_parse_titulo(titulo, nome_esperado, peso_esperado):
    nome, peso = ex.parse_titulo(titulo)
    assert peso == peso_esperado
    assert nome == nome_esperado


def test_parse_titulo_sem_peso():
    nome, peso = ex.parse_titulo("Café Especial da Casa")
    assert peso is None
    assert nome == "Café Especial da Casa"


def test_regex_original_do_agents_md_falhava(cards):
    """Documenta o recon: o PADRAO_TITULO do AGENTS.md §4.1 não serve para os dados reais."""
    padrao_original = re.compile(
        r"^Café\s+(?P<nome>.+?)\s*-\s*(?P<peso>\d+)\s*(?P<unidade>g|kg)$", re.IGNORECASE
    )
    titulos = [c["titulo"] for c in cards.values()]
    falhas = [t for t in titulos if not padrao_original.match(t)]
    assert len(falhas) > len(titulos) / 2, "esperado que o regex original falhasse na maioria"


# --------------------------------------------------------------------------
# parse_torra / parse_processo
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "titulo, esperado",
    [
        ("Café Coletânea Torra Clara em Grãos Bravo", "clara"),
        ("Café Em Grãos Torra Média Moderado Zaro Café", "média"),
        ("Café Grão Torra Média DuPan", "média"),
        ("Café Grão Torra Intensa DuPan", "intensa"),
        ("Café Torra Média-Clara da Casa", "média-clara"),
        ("Café Torrado em Grãos Luvizotto", None),
    ],
)
def test_parse_torra(titulo, esperado):
    assert ex.parse_torra(titulo) == esperado


@pytest.mark.parametrize(
    "titulo, esperado",
    [
        ("Café Descafeinado Torrado em Grãos Baobá", "descafeinado"),
        ("Café Natural do Cerrado", "natural"),
        ("Café Honey da Fazenda", "honey"),
        ("Café Torrado em Grãos Luvizotto", None),
    ],
)
def test_parse_processo(titulo, esperado):
    assert ex.parse_processo(titulo) == esperado


# --------------------------------------------------------------------------
# Metadados do catálogo (cache Apollo da própria listagem)
# --------------------------------------------------------------------------

def test_metadados_do_catalogo_cobrem_quase_tudo(cards):
    """Marca/origem/torra vêm do `__STATE__` embutido, não do título (AGENTS.md §4.1/§4.2)."""
    assert sum(1 for c in cards.values() if c["marca"]) == 147, "brand existe em todos"
    assert sum(1 for c in cards.values() if c["origem"]) == 143, "Origem falta em 4"
    # 89 com a especificação de torra + 5 que só o título informa (1 está nos dois)
    assert sum(1 for c in cards.values() if c["torra"]) == 94


def test_torra_estruturada_vem_do_catalogo(cards):
    estruturada = set()
    for n in range(1, 8):
        for bloco in ex.ESTADO_RE.findall(ler_fixture(f"listagem_p{n}.html.gz")):
            estado = json.loads(bloco)
            for chave, produto in estado.items():
                if (
                    chave.lstrip("$").startswith("Product:")
                    and isinstance(produto, dict)
                    and produto.get("link")
                ):
                    meta = ex._metadados_produto(estado, produto)
                    if meta["torra"]:
                        estruturada.add(ex.url_canonica(produto["link"]))
    assert len(estruturada & set(cards)) == 89


def test_torra_do_catalogo_substitui_a_do_titulo(cards):
    # título não menciona torra; a especificação diz "Média"
    blend = cards["https://www.santaluzia.com.br/------500-720348/p"]
    assert blend["marca"] == "Santo Grão"
    assert blend["origem"] == "Brasil"
    assert blend["torra"] == "média"


def test_torra_do_titulo_fica_quando_nao_ha_especificacao(cards):
    # DuPan informa "Torra Intensa" no título, mas não tem a especificação no catálogo
    dupan = cards["https://www.santaluzia.com.br/cafe-grao-torra-intensa-dupan-250g--3050858/p"]
    assert dupan["torra"] == "intensa"
    assert dupan["marca"] == "Dupan"  # caixa vem do catálogo, não da lista manual


def test_origem_composta_multiplos_valores(cards):
    illy = cards["https://www.santaluzia.com.br/cafe-torrado-em-graos-illy-250-570052/p"]
    assert illy["origem"] == "Importado, Itália"


def test_card_sem_origem_no_catalogo(cards):
    # Zaro "Reserva Especial" não tem a especificação Origem
    sem = cards["https://www.santaluzia.com.br/cafe-em-graos-torra-clara-reserva-suave-zaro-cafe-250g-3119483/p"]
    assert sem["origem"] is None
    assert sem["marca"] == "Zaro Café"


@pytest.mark.parametrize("chave", ["Product:p1", "$Product:p1"])
def test_resolver_ids_com_e_sem_cifrao(chave):
    """Ao vivo os ids do cache vêm com `$`; na captura de 10/2026, sem."""
    estado = {chave: {"name": "Torra"}}
    assert ex._resolver(estado, {"id": "Product:p1"}) == {"name": "Torra"}
    assert ex._resolver(estado, {"id": "$Product:p1"}) == {"name": "Torra"}
    assert ex._resolver(estado, {"id": "Product:sumido"}) is None


# --------------------------------------------------------------------------
# extração da listagem
# --------------------------------------------------------------------------

def test_pagina_de_produtos():
    cards = ex.extrair_cards(ler_fixture("listagem_p1.html.gz"))
    assert len(cards) == 24
    for card in cards:
        assert card["url"].startswith("https://www.santaluzia.com.br/")
        assert card["url"].endswith("/p") or "/p" in card["url"]
        assert card["preco"] and card["preco"] > 0
        assert card["peso_g"] in PESOS_CONHECIDOS


def test_pagina_parcial():
    assert len(ex.extrair_cards(ler_fixture("listagem_p7.html.gz"))) == 3


def test_pagina_vazia_e_o_criterio_de_parada():
    """A 8ª página responde HTTP 200 com HTML normal, mas sem nenhum produto."""
    html = ler_fixture("listagem_p8_vazia.html.gz")
    assert len(html) > 100_000  # não é uma página de erro
    assert ex.extrair_cards(html) == []


def test_conjunto_completo_de_produtos(cards):
    assert len(cards) == 147
    for card in cards.values():
        assert card["nome"] and card["nome"].lower().startswith("café")
        assert card["peso_g"] in PESOS_CONHECIDOS
        assert 20 <= card["preco"] <= 1000
        assert card["preco_original"] is None or card["preco_original"] >= card["preco"]


def test_promocao(cards):
    promo = [c for c in cards.values() if c["em_promocao"]]
    assert len(promo) == 9
    for card in promo:
        assert card["preco_original"] > card["preco"]
        assert card["nome"]  # nome utilizável no dashboard


def test_titulo_sigue_informando_torra_e_processo(cards):
    """AGENTS.md §4.2: 6 títulos dizem a torra (89 têm a especificação) e 2 o processo."""
    assert sum(1 for c in cards.values() if ex.parse_torra(c["nome"])) == 6
    assert sum(1 for c in cards.values() if c["processo"]) == 2


def test_regressao_contra_snapshot(cards, esperado):
    """Os 51 produtos históricos do SSR seguem idênticos (URL, preço e campos)."""
    assert len(cards) == 147
    assert set(esperado).issubset(set(cards))
    for url, referencia in esperado.items():
        atual = cards[url]
        assert atual["nome"] == referencia["nome"]
        assert atual["peso_g"] == referencia["peso_g"]
        assert atual["preco"] == referencia["preco"]
        assert atual["preco_original"] == referencia["preco_original"]
        assert atual["em_promocao"] == referencia["em_promocao"]


def test_produto_esgotado_no_state_e_ignorado():
    """Produto com `AvailableQuantity == 0` mantém preço antigo no cache e não entra."""
    estado = {
        '$ROOT_QUERY.productSearch({"from":0})': {
            "products": [{"id": "$Product:ok"}, {"id": "$Product:esgotado"}],
        },
        "$Product:ok": {
            "productName": "Café Em Stock - 250g",
            "brand": "Marca A",
            "link": "/cafe-em-stock-250g/p",
            'items({"filter":"ALL_AVAILABLE"})': [{"id": "Item:ok"}],
        },
        "Item:ok": {"sellers": [{"id": "Seller:ok"}]},
        "Seller:ok": {"sellerDefault": True, "commertialOffer": {"id": "Offer:ok"}},
        "Offer:ok": {"AvailableQuantity": 10, "Price": 50, "ListPrice": 60},
        "$Product:esgotado": {
            "productName": "Café Esgotado - 1kg",
            "brand": "Marca B",
            "link": "/cafe-esgotado-1kg/p",
            'items({"filter":"ALL_AVAILABLE"})': [{"id": "Item:oos"}],
        },
        "Item:oos": {"sellers": [{"id": "Seller:oos"}]},
        "Seller:oos": {"sellerDefault": False, "commertialOffer": {"id": "Offer:oos"}},
        "Offer:oos": {"AvailableQuantity": 0, "Price": 169, "ListPrice": 169},
    }
    html = f'<template data-varname="__STATE__"><script>{json.dumps(estado)}</script></template>'

    produtos = ex.extrair_cards(html)
    assert len(produtos) == 1
    assert produtos[0]["nome"] == "Café Em Stock"
    assert produtos[0]["peso_g"] == 250
    assert produtos[0]["preco"] == 50.0
    assert produtos[0]["preco_original"] == 60.0
    assert produtos[0]["em_promocao"] is True
    assert produtos[0]["marca"] == "Marca A"


def test_extrair_cards_html_sem_state_retorna_vazio():
    assert ex.extrair_cards("<html><body>sem state</body></html>") == []


def test_url_canonica_remove_rastreio():
    assert ex.url_canonica("/cafe-x-123/p?utm_source=zap&skuId=7") == (
        "https://www.santaluzia.com.br/cafe-x-123/p?skuId=7"
    )


# --------------------------------------------------------------------------
# Teste de rede (opt-in): valida contra a listagem ao vivo
# --------------------------------------------------------------------------

@pytest.mark.skipif(os.getenv("CAFE_LIVE") != "1", reason="defina CAFE_LIVE=1 para rodar contra o site")
def test_listagem_ao_vivo():
    from scrapers import fetch

    estado = fetch.EstadoRede()
    with fetch.criar_client() as client:
        fetch.carregar_robots(client, estado)
        cards = ex.extrair_cards(fetch.baixar(client, config.LISTAGEM_URL, estado))
    assert len(cards) >= config.GUARDA_MIN_PRODUTOS
    assert all(c["preco"] for c in cards)
