"""Extração dos dados a partir da PÁGINA DE LISTAGEM (AGENTS.md §4).

Regra de ouro: tudo vem da página de listagem. Nenhuma função aqui acessa
página de detalhe de produto.

Recon de 13/10/2026 (atualizado em 28/12/2026):
- O PADRAO_TITULO original do AGENTS.md (ancorado, exigindo " - ") falhava em
  38 dos 51 títulos SSR (74%): travessão "–" em vez de hífen, títulos sem
  separador ("Café em Grãos Acaiá Guaspari 250g") e nome com número no meio
  ("Café Em Grãos Nanolote Orgânico Catiguá 1 Lobo do Serrote 250g").
  A regra abaixo — normalizar travessões e tomar o ÚLTIMO token <número><g|kg>
  como peso — extrai peso e nome em 100% dos títulos.
- A VTEX IO server-rendered traz **24 produtos por página** no cache Apollo
  embutido (`data-varname="__STATE__"`, `ROOT_QUERY.productSearch`), mas o HTML
  SSR renderiza apenas os **8 primeiros** cards `[class*="galleryItem"]` (o
  React hidrata os outros 16 no navegador). Por isso `extrair_cards` lê direto
  do `__STATE__`, recuperando os 147 produtos das fixtures (vs. 51 no DOM) e
  ~132 ativos ao vivo (vs. 48 no DOM), sem nenhuma requisição extra.
- Produtos esgotados (`AvailableQuantity == 0`) mantêm preço antigo no
  `commertialOffer` do `__STATE__` e são ignorados.
- Não existe preço de Pix na listagem: há um único `Price` e, em promoção,
  `ListPrice > Price`.
- Marca, origem e torra estruturada vêm do próprio produto no `__STATE__`;
  torra/processo continuam com fallback/regex no título.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from . import config

log = logging.getLogger(__name__)

# Travessões/hífens tipográficos viram hífen simples antes do parsing.
TRAVESSOES_RE = re.compile(r"\s*[\u2010-\u2015\u2212]\s*")

# Bloco do cache Apollo embutido na listagem (fonte completa dos produtos).
ESTADO_RE = re.compile(r'data-varname="__STATE__">\s*<script>(.*?)</script>', re.S)

# O ÚLTIMO <número><unidade> do título é o peso (ver docstring do módulo).
PESO_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(kg|g)\b", re.IGNORECASE)

# Torra: aceita "torra clara", "torra média", "torra média-clara", "torra média escura",
# "torra escura" e "torra intensa" (esta última existe na listagem: DuPan).
TORRA_RE = re.compile(
    r"torra\s+(clara|m[ée]dia(?:\s*[-\s]\s*(?:clara|escura))?|escura|intensa)",
    re.IGNORECASE,
)

PROCESSO_RE = re.compile(r"(natural|honey|fermentado|descafeinado|pulped)", re.IGNORECASE)

# Parâmetros de rastreio que não identificam o produto (a URL é a chave única).
PARAMETROS_LIXO = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
                   "gclid", "fbclid", "src", "ref", "_ga"}


def parse_titulo(titulo: str | None) -> tuple[str | None, int | None]:
    """Extrai (nome, peso_g) do título do card.

    peso_g em gramas; "1kg" -> 1000. Retorna None no peso quando não há token de peso.
    """
    if not titulo:
        return None, None
    texto = TRAVESSOES_RE.sub(" - ", titulo).strip()
    pesos = list(PESO_RE.finditer(texto))
    if not pesos:
        return re.sub(r"\s+", " ", texto).strip(" -") or None, None
    ultimo = pesos[-1]
    valor = float(ultimo.group(1).replace(",", "."))
    peso_g = int(round(valor * 1000)) if ultimo.group(2).lower() == "kg" else int(round(valor))
    nome = re.sub(r"\s+", " ", texto[: ultimo.start()]).strip(" -").strip()
    return nome or None, peso_g


def parse_torra(nome: str | None) -> str | None:
    """Torra extraída do título; None quando o título não informa (AGENTS.md §4.2)."""
    if not nome:
        return None
    m = TORRA_RE.search(nome)
    return re.sub(r"\s+", " ", m.group(1)).lower() if m else None


def parse_processo(nome: str | None) -> str | None:
    """Processo extraído do título; None quando o título não informa (AGENTS.md §4.2)."""
    if not nome:
        return None
    m = PROCESSO_RE.search(nome)
    return m.group(1).lower() if m else None


# --------------------------------------------------------------------------
# Metadados do catálogo (cache Apollo embutido na listagem)
# --------------------------------------------------------------------------

def _resolver(estado: dict, referencia):
    """Resolve uma referência `{"id": ...}` do cache Apollo para o objeto real.

    Ao vivo os ids vêm com `$` prefixado (na captura de 13/10/2026 não vinham):
    testa as duas formas, depois o id cru. None quando o objeto não existe.
    """
    if not isinstance(referencia, dict) or "id" not in referencia:
        return referencia if isinstance(referencia, dict) else None
    chave = referencia["id"]
    for candidata in (chave, chave if chave.startswith("$") else "$" + chave, chave.lstrip("$")):
        if candidata in estado:
            return estado[candidata]
    return None


def _especificacoes(estado: dict, referencias):
    """Percorre os grupos de especificação (aninhados) e produz (nome, values)."""
    for referencia in referencias or []:
        grupo = _resolver(estado, referencia)
        if not grupo:
            continue
        if "specifications" in grupo:
            yield from _especificacoes(estado, grupo["specifications"])
        elif "name" in grupo:
            yield grupo["name"], grupo.get("values")


def _valores(values) -> list | str | None:
    """`values` da VTEX: `{"type":"json","json":[...]}`; aceita também string crua."""
    if isinstance(values, dict):
        for chave in ("json", "string", "value"):
            if chave in values:
                return values[chave]
        return None
    return values


def _texto_lista(valor) -> str | None:
    """Valor da especificação como texto: `["Importado","Itália"]` -> "Importado, Itália"."""
    if not valor:
        return None
    if isinstance(valor, (list, tuple)):
        return ", ".join(str(item).strip() for item in valor if item and str(item).strip()) or None
    return str(valor).strip() or None


def _caminho(url: str | None) -> str | None:
    """Caminho do produto sem query — a URL canônica do card pode levar `skuId`."""
    if not url:
        return None
    return urlsplit(urljoin(config.BASE_URL, url)).path.rstrip("/")


def _metadados_produto(estado: dict, produto: dict) -> dict:
    """Extrai marca, origem e torra estruturada de um objeto `Product` do `__STATE__`."""
    campos: dict[str, list] = {}
    for nome, values in _especificacoes(estado, produto.get("specificationGroups")):
        campos.setdefault(nome, _valores(values))
    torra = _texto_lista(campos.get("Torra"))
    return {
        "marca": produto.get("brand") or None,
        "origem": _texto_lista(campos.get("Origem")),
        "torra": torra.lower() if torra else None,
    }


def extrair_metadados(html: str) -> dict[str, dict]:
    """Marca, origem e torra do cache Apollo embutido na própria listagem.

    A VTEX IO server-rendered acompanha cada página de um bloco JSON
    (`data-varname="__STATE__"`) com o produto inteiro — `brand`,
    `specificationGroups` —, então esses campos não dependem do título nem de
    página de detalhe (AGENTS.md §4.1 e §4.2). Chave: caminho do produto.

    Sem bloco (página vazia, layout mudado) devolve dict vazio.
    """
    indice: dict[str, dict] = {}
    for bloco in ESTADO_RE.findall(html):
        try:
            estado = json.loads(bloco)
        except ValueError:
            log.warning("bloco __STATE__ da listagem não é JSON válido")
            continue
        for chave, produto in estado.items():
            if not chave.lstrip("$").startswith("Product:") or not isinstance(produto, dict):
                continue
            if not produto.get("link"):
                continue
            indice[_caminho(url_canonica(produto["link"]))] = _metadados_produto(estado, produto)
    return indice


def url_canonica(href: str | None, base: str = config.BASE_URL) -> str | None:
    """URL absoluta do produto, sem query/fragmento de rastreio (chave única estável)."""
    if not href:
        return None
    partes = urlsplit(urljoin(base, href))
    query = "&".join(
        p for p in partes.query.split("&") if p and p.split("=")[0].lower() not in PARAMETROS_LIXO
    )
    return urlunsplit((partes.scheme, partes.netloc, partes.path.rstrip("/"), query, ""))


def _selecionar_oferta(estado: dict, produto: dict) -> tuple[bool, dict | None]:
    """Retorna `(disponivel, commertialOffer)` para um produto do `__STATE__`.

    Sem nenhuma oferta no schema devolve `(True, None)` para que o produto siga
    com `preco=None` e a guarda de sanidade (`GUARDA_MAX_SEM_PRECO`) alerte se
    o formato mudar. Quando há ofertas e todas têm `AvailableQuantity <= 0`,
    devolve `(False, None)` — produto esgotado mantém preço antigo no cache e
    não deve entrar como disponível.
    """
    chave_items = next((k for k in produto if k == "items" or k.startswith("items(")), None)
    items = produto.get(chave_items) or [] if chave_items else []
    ofertas: list[tuple[bool, dict]] = []
    for ref_item in items:
        item = _resolver(estado, ref_item)
        if not item:
            continue
        for ref_seller in item.get("sellers") or []:
            seller = _resolver(estado, ref_seller)
            if not seller:
                continue
            oferta = _resolver(estado, seller.get("commertialOffer"))
            if oferta:
                ofertas.append((bool(seller.get("sellerDefault")), oferta))

    if not ofertas:
        return True, None

    disponiveis = [(padrao, co) for padrao, co in ofertas if (co.get("AvailableQuantity") or 0) > 0]
    if not disponiveis:
        return False, None

    escolhida = next((co for padrao, co in disponiveis if padrao), disponiveis[0][1])
    return True, escolhida


def _extrair_produto_state(estado: dict, produto: dict) -> dict | None:
    """Converte um objeto `Product` do `__STATE__` no dicionário do scraper."""
    titulo = (produto.get("productName") or "").strip()
    if not titulo:
        return None
    disponivel, oferta = _selecionar_oferta(estado, produto)
    if not disponivel:
        return None

    url = url_canonica(produto.get("link"))
    nome, peso_g = parse_titulo(titulo)

    preco = None
    preco_original = None
    if oferta is not None:
        raw_preco = oferta.get("Price")
        preco = float(raw_preco) if raw_preco is not None and raw_preco > 0 else None
        raw_lista = oferta.get("ListPrice")
        preco_original = float(raw_lista) if raw_lista is not None and raw_lista > 0 else None

    em_promocao = bool(preco_original and preco and preco_original > preco)
    meta = _metadados_produto(estado, produto)
    # a especificação vale mais que o título, mas o título cobre o que o
    # catálogo não informa (ex.: DuPan diz "Torra Intensa" só no nome)
    torra = meta["torra"] or parse_torra(nome or titulo)
    return {
        "titulo": titulo,
        "nome": nome or titulo,
        "url": url,
        "peso_g": peso_g,
        "preco": preco,
        "preco_original": preco_original if em_promocao else None,
        "em_promocao": em_promocao,
        "torra": torra,
        "processo": parse_processo(nome or titulo),
        "marca": meta["marca"],
        "origem": meta["origem"],
    }


def extrair_cards(html: str) -> list[dict]:
    """Extrai os produtos disponíveis de uma página de listagem via `__STATE__`.

    A VTEX IO renderiza apenas 8 cards `[class*="galleryItem"]` no SSR, mas
    embute os 24 produtos completos da página em `ROOT_QUERY.productSearch`
    dentro de `data-varname="__STATE__"`. Página vazia traz `products: []` e
    devolve lista vazia — é esse o critério de parada da paginação.
    """
    produtos = []
    encontrou_busca = False
    for bloco in ESTADO_RE.findall(html):
        try:
            estado = json.loads(bloco)
        except ValueError:
            log.warning("bloco __STATE__ da listagem não é JSON válido")
            continue
        for chave, valor in estado.items():
            if not (
                isinstance(valor, dict)
                and "products" in valor
                and chave.lstrip("$").startswith("ROOT_QUERY.productSearch")
            ):
                continue
            encontrou_busca = True
            for ref in valor.get("products") or []:
                produto_state = _resolver(estado, ref)
                if not produto_state:
                    continue
                produto = _extrair_produto_state(estado, produto_state)
                if produto:
                    produtos.append(produto)
    if not encontrou_busca:
        log.warning("bloco __STATE__ sem productSearch na página")
    return produtos
