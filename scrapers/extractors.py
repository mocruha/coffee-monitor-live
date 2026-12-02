"""Extração dos dados a partir da PÁGINA DE LISTAGEM (AGENTS.md §4).

Regra de ouro: tudo vem da página de listagem. Nenhuma função aqui acessa
página de detalhe de produto — inclusive marca, origem e torra, que a VTEX
já embute na própria listagem (ver `extrair_metadados`).

Recon de 13/10/2026, contra os 51 produtos reais da categoria:
- O PADRAO_TITULO original do AGENTS.md (ancorado, exigindo " - ") falhava em
  38 dos 51 títulos (74%): travessão "–" em vez de hífen, títulos sem separador
  ("Café em Grãos Acaiá Guaspari 250g") e nome com número no meio
  ("Café Em Grãos Nanolote Orgânico Catiguá 1 Lobo do Serrote 250g").
  A regra abaixo — normalizar travessões e tomar o ÚLTIMO token <número><g|kg>
  como peso — extrai peso e nome em 51/51.
- O card expõe um único preço (sellingPrice) e, quando há promoção, o "De"
  riscado (listPrice). Não existe preço de Pix na listagem.

Recon de 02/12/2026, contra os 50 produtos ao vivo:
- A VTEX IO server-rendered embute, junto dos cards, um cache Apollo
  (`data-varname="__STATE__"`, JSON) com o produto inteiro: `brand`
  (50/50), `Origem` (49/50) e `Torra` (24/50). Do mesmo bloco saem preço e
  link — a extração DOM abaixo continua só para o card.
- Torra/processo NÃO têm campo estruturado em processo de produção; o texto
  livre fala em "dulçor natural", não em método colhido. Sem coluna.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from . import config

log = logging.getLogger(__name__)

# Travessões/hífens tipográficos viram hífen simples antes do parsing.
TRAVESSOES_RE = re.compile(r"\s*[\u2010-\u2015\u2212]\s*")

# Bloco do cache Apollo embutido na listagem (a fonte de marca/origem/torra).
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

# "R$ 1.234,56" -> 1234.56
PRECO_BRL_RE = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})")

# Parâmetros de rastreio que não identificam o produto (a URL é a chave única).
PARAMETROS_LIXO = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
                   "gclid", "fbclid", "src", "ref", "_ga"}


def parse_preco(texto: str | None) -> float | None:
    """Converte o texto de preço do card ("R$ 67,00") em float. None se não houver preço.

    Atenção: a VTEX fatia o preço em spans (moeda, inteiro, decimal), então o texto
    extraído vem espaçado — "R$ 82 , 00". A normalização abaixo remove TODOS os
    espaços antes de casar o padrão; sem ela, o preço vira None silenciosamente.
    """
    if not texto:
        return None
    normalizado = re.sub(r"\s+", "", texto.replace("\xa0", ""))
    m = PRECO_BRL_RE.search(normalizado)
    if not m:
        return None
    return float(m.group(1).replace(".", "") + "." + m.group(2))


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


def extrair_metadados(html: str) -> dict[str, dict]:
    """Marca, origem e torra do cache Apollo embutido na própria listagem.

    A VTEX IO server-rendered acompanha cada página de um bloco JSON
    (`data-varname="__STATE__"`) com o produto inteiro — `brand`,
    `specificationGroups` —, então esses campos não dependem do título nem de
    página de detalhe (AGENTS.md §4.1 e §4.2). Chave: caminho do produto.

    Sem bloco (página vazia, layout mudado) devolve dict vazio e a extração
    dos cards segue; a falta de metadado é reportada em `extrair_cards`.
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
            campos: dict[str, list] = {}
            for nome, values in _especificacoes(estado, produto.get("specificationGroups")):
                campos.setdefault(nome, _valores(values))
            torra = _texto_lista(campos.get("Torra"))
            indice[_caminho(url_canonica(produto["link"]))] = {
                "marca": produto.get("brand") or None,
                "origem": _texto_lista(campos.get("Origem")),
                "torra": torra.lower() if torra else None,
            }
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


def _texto_do(card, seletor: str) -> str | None:
    """Texto do primeiro elemento que casa com o seletor CSS (None se ausente)."""
    elemento = card.select_one(seletor)
    return elemento.get_text(" ", strip=True) if elemento else None


def extrair_produto(card) -> dict | None:
    """Extrai um card (elemento BeautifulSoup) para dicionário.

    `marca`/`origem` nascem None e são preenchidas por `extrair_cards` com os
    metadados do cache Apollo da mesma página; `torra` fica com o valor do
    título, que `extrair_cards` substitui pela especificação quando ela existe.

    Retorna None se o card não tiver nome (card de propaganda/placeholder).
    """
    titulo = _texto_do(card, '[class*="productName"]') or _texto_do(card, "h3")
    if not titulo:
        return None
    link = card.select_one('a[class*="clearLink"]') or card.select_one("a[href]")
    url = url_canonica(link.get("href") if link else None)
    nome, peso_g = parse_titulo(titulo)
    preco = parse_preco(_texto_do(card, '[class*="sellingPrice"]'))
    preco_original = parse_preco(_texto_do(card, '[class*="listPrice"]'))
    em_promocao = bool(preco_original and preco and preco_original > preco)
    return {
        "titulo": titulo,
        "nome": nome or titulo,
        "url": url,
        "peso_g": peso_g,
        "preco": preco,
        "preco_original": preco_original if em_promocao else None,
        "em_promocao": em_promocao,
        "torra": parse_torra(nome or titulo),
        "processo": parse_processo(nome or titulo),
        "marca": None,
        "origem": None,
    }


def extrair_cards(html: str) -> list[dict]:
    """Extrai todos os cards de produto de uma página de listagem.

    Cada card é um `galleryItem` do resultado de busca da VTEX IO. Página sem
    produto (fim da paginação) devolve lista vazia — é esse o critério de parada.

    Marca, origem e torra vêm do cache Apollo da mesma página
    (`extrair_metadados`), casado por caminho; sem casamento o card fica com a
    torra do título e marca/origem em branco, e o aviso abaixo vira alarme de
    que o bloco sumiu da página.
    """
    metadados = extrair_metadados(html)
    soup = BeautifulSoup(html, "lxml")
    produtos = []
    sem_metadados = 0
    for card in soup.select('[class*="galleryItem"]'):
        produto = extrair_produto(card)
        if not produto:
            continue
        extra = metadados.get(_caminho(produto["url"]))
        if extra:
            produto["marca"] = extra["marca"]
            produto["origem"] = extra["origem"]
            # a especificação vale mais que o título, mas o título cobre o que o
            # catálogo não informa (ex.: DuPan diz "Torra Intensa" só no nome)
            produto["torra"] = extra["torra"] or produto["torra"]
        else:
            sem_metadados += 1
        produtos.append(produto)
    if produtos and sem_metadados == len(produtos):
        log.warning("nenhum card casou com o cache __STATE__ da página")
    return produtos
