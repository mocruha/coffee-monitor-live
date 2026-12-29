"""Camada de leitura do dashboard (Python puro + SQLAlchemy, sem pandas).

Regra: aqui é **somente leitura**. O painel nunca escreve no banco — quem
escreve é o scraper (`python -m scrapers.santa_luzia`). A garantia é de
política: nenhuma função deste módulo emite comandos de escrita (há um teste
que varre este arquivo por isso:
`tests/test_dashboard_dados.py::test_dashboard_nao_escreve`).

A variação compara o preço atual com a **última coleta de pelo menos 7 dias
atrás** (ou com a primeira aparição, para cafés mais novos), calculada em SQL
antes do filtro do snapshot mais recente. Se o filtro viesse antes, cada
produto apareceria uma única vez e não haveria com o que comparar — sem erro
nenhum (ver AGENTS.md §6).
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from scrapers import base, config

FUSO = ZoneInfo(config.TZ_EXIBICAO)

CONSULTA_ATUAL = """
WITH corte AS (
    -- a janela é relativa à coleta mais recente, não ao relógio do servidor
    SELECT datetime((SELECT MAX(data_coleta) FROM precos), '-7 days') AS limite
),
referencia AS (
    -- última coleta de cada produto com pelo menos 7 dias: é a base da variação
    SELECT produto_id, preco, data_coleta
    FROM (
        SELECT produto_id, preco, data_coleta,
               ROW_NUMBER() OVER (PARTITION BY produto_id ORDER BY data_coleta DESC) AS posicao
        FROM precos
        WHERE datetime(data_coleta) <= (SELECT limite FROM corte)
    )
    WHERE posicao = 1
),
primeira AS (
    -- fallback para cafés com menos de 7 dias de histórico: a primeira aparição
    SELECT produto_id, preco, data_coleta
    FROM (
        SELECT produto_id, preco, data_coleta,
               ROW_NUMBER() OVER (PARTITION BY produto_id ORDER BY data_coleta) AS posicao
        FROM precos
    )
    WHERE posicao = 1
),
historico AS (
    SELECT produto_id,
           data_coleta,
           preco,
           preco_original,
           em_promocao,
           ROW_NUMBER() OVER (PARTITION BY produto_id ORDER BY data_coleta DESC) AS posicao,
           -- piso histórico: MIN() na CTE, ANTES do filtro posicao = 1.
           -- Depois do filtro cada produto teria uma linha só e o piso seria o preço de hoje.
           MIN(preco) OVER (PARTITION BY produto_id) AS preco_piso,
           -- primeira aparição do produto: é o que define "novidade" no painel.
           -- `criado_em` não serve: numa migração todos nascem no mesmo dia.
           MIN(data_coleta) OVER (PARTITION BY produto_id) AS primeira_visao
    FROM precos
)
SELECT p.id            AS produto_id,
       p.nome          AS nome,
       p.url           AS url,
       p.marca         AS marca,
       p.origem        AS origem,
       p.torra         AS torra,
       p.processo      AS processo,
       p.peso_g        AS peso_g,
       p.ativo         AS ativo,
       p.ultima_visao  AS ultima_visao,
       h.preco            AS preco,
       h.preco_original   AS preco_original,
       h.em_promocao      AS em_promocao,
       h.data_coleta      AS data_coleta,
       COALESCE(r.preco, f.preco)           AS preco_referencia,
       COALESCE(r.data_coleta, f.data_coleta) AS data_referencia,
       h.preco_piso       AS preco_piso,
       h.primeira_visao   AS primeira_visao
FROM historico h
JOIN produtos p ON p.id = h.produto_id
LEFT JOIN referencia r ON r.produto_id = h.produto_id
LEFT JOIN primeira f ON f.produto_id = h.produto_id
WHERE h.posicao = 1
"""

CONSULTA_HISTORICO = """
SELECT pc.data_coleta, pc.preco, pc.preco_original, pc.em_promocao
FROM precos pc
WHERE pc.produto_id = :produto_id
ORDER BY pc.data_coleta
"""

CONSULTA_HISTORICO_TODOS = """
SELECT produto_id, data_coleta, preco, preco_original, em_promocao
FROM precos
ORDER BY produto_id, data_coleta
"""

CONSULTA_DIAS = """
SELECT produto_id,
       COUNT(DISTINCT date(datetime(data_coleta, '-3 hours'))) AS dias
FROM precos
GROUP BY produto_id
"""

CONSULTA_COLETAS = """
SELECT id, iniciada_em, finalizada_em, paginas, requisicoes,
       itens_vistos, itens_gravados, status, mensagem
FROM coletas
ORDER BY id DESC
LIMIT :limite
"""


def criar_engine(url: str | None = None) -> Engine:
    """Engine de leitura (mesma fonte única de conexão do scraper)."""
    return base.criar_engine(url)


def _invalido(valor: float | None) -> bool:
    return valor is None or (isinstance(valor, float) and math.isnan(valor))


def _para_brt(valor: datetime | str | None) -> datetime | None:
    """Converte timestamp UTC do SQLite (naive ou aware) para horário de Brasília."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        texto = str(valor).strip()
        if not texto:
            return None
        if texto.endswith("Z"):
            texto = texto[:-1] + "+00:00"
        dt = datetime.fromisoformat(texto)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(FUSO)


def formatar_brl(valor: float | None) -> str:
    """1234.56 -> 'R$ 1.234,56'."""
    if _invalido(valor):
        return "—"
    return "R$ " + f"{float(valor):,.2f}".replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def formatar_pct(valor: float | None) -> str:
    """Variação percentual com seta e vírgula decimal: -20.0 -> '▼ -20,00%'."""
    if _invalido(valor):
        return "—"
    v = float(valor)
    numero = f"{abs(v):.2f}".replace(".", ",")
    if v > 0:
        return f"▲ +{numero}%"
    if v < 0:
        return f"▼ -{numero}%"
    return f"{numero}%"


def formatar_peso(peso_g: float | int | None) -> str:
    """250 -> '250g', 1000 -> '1kg', 1500 -> '1,5kg'; None/NaN -> texto explicativo."""
    if _invalido(peso_g):
        return "peso não informado"
    valor = float(peso_g)
    if valor < 1000:
        return f"{valor:g}g"
    return f"{valor / 1000:g}".replace(".", ",") + "kg"


def _na_faixa(valor: float | None, faixa: tuple[float, float] | None) -> bool:
    """Checagem de faixa que **não descarta** valor desconhecido (`None`)."""
    if faixa is None or valor is None:
        return True
    return faixa[0] <= valor <= faixa[1]


def opcoes_produto(produtos: list[dict]) -> list[tuple[int, str]]:
    """(produto_id, rótulo) do seletor do gráfico — com peso e nunca repetido."""
    rotulos = []
    for prod in produtos:
        peso = formatar_peso(prod.get("peso_g"))
        rotulos.append(
            f"{prod['nome']} · {peso}" if peso != "peso não informado" else prod["nome"]
        )
    contagem = Counter(rotulos)
    return [
        (int(prod["produto_id"]), f"{rotulo} · #{int(prod['produto_id'])}" if contagem[rotulo] > 1 else rotulo)
        for prod, rotulo in zip(produtos, rotulos)
    ]


def filtrar(
    produtos: list[dict],
    *,
    busca: str = "",
    marcas: list[str] | None = None,
    pesos: list[int] | None = None,
    torras: list[str] | None = None,
    origens: list[str] | None = None,
    faixa_preco: tuple[float, float] | None = None,
    faixa_kg: tuple[float, float] | None = None,
    so_promo: bool = False,
) -> list[dict]:
    """Aplica os filtros do catálogo em memória (busca literal case-insensitive)."""
    termo = busca.lower()
    marcas_set = set(marcas) if marcas else None
    pesos_set = set(pesos) if pesos else None
    torras_set = set(torras) if torras else None
    origens_set = set(origens) if origens else None

    resultado = []
    for prod in produtos:
        if termo and termo not in (prod.get("nome") or "").lower():
            continue
        if marcas_set is not None and prod.get("marca") not in marcas_set:
            continue
        if pesos_set is not None and prod.get("peso_g") not in pesos_set:
            continue
        if torras_set is not None and prod.get("torra") not in torras_set:
            continue
        if origens_set is not None and prod.get("origem") not in origens_set:
            continue
        if not _na_faixa(prod.get("preco"), faixa_preco):
            continue
        if not _na_faixa(prod.get("preco_por_kg"), faixa_kg):
            continue
        if so_promo and not prod.get("em_promocao"):
            continue
        resultado.append(prod)
    return resultado


def _com_engine(engine: Engine | None) -> tuple[Engine, bool]:
    if engine is not None:
        return engine, False
    return criar_engine(), True


def carregar_produtos(engine: Engine | None = None) -> list[dict]:
    """Um dicionário por produto com o preço atual e a variação de 7 dias."""
    eng, criado = _com_engine(engine)
    try:
        with eng.connect() as con:
            linhas = con.execute(text(CONSULTA_ATUAL)).mappings().all()
    finally:
        if criado:
            eng.dispose()

    produtos: list[dict] = []
    for linha in linhas:
        preco = float(linha["preco"]) if linha["preco"] is not None else None
        peso_g = int(linha["peso_g"]) if linha["peso_g"] is not None else None
        preco_por_kg = round(preco / peso_g * 1000, 2) if (preco is not None and peso_g) else None
        preco_original = float(linha["preco_original"]) if linha["preco_original"] is not None else None
        preco_piso = float(linha["preco_piso"]) if linha["preco_piso"] is not None else None

        data_coleta = _para_brt(linha["data_coleta"])
        primeira_visao = _para_brt(linha["primeira_visao"])
        data_ref_raw = _para_brt(linha["data_referencia"])
        preco_ref_raw = float(linha["preco_referencia"]) if linha["preco_referencia"] is not None else None

        mesma_coleta = data_ref_raw is None or (data_coleta is not None and data_ref_raw == data_coleta)
        if mesma_coleta:
            data_referencia = None
            preco_referencia = None
        else:
            data_referencia = data_ref_raw
            preco_referencia = preco_ref_raw

        referencia_e_primeira = bool(
            data_referencia is not None
            and primeira_visao is not None
            and data_referencia == primeira_visao
        )
        if preco is not None and preco_referencia is not None and preco_referencia > 0:
            variacao_pct = round(100 * (preco - preco_referencia) / preco_referencia, 2)
        else:
            variacao_pct = None

        if preco is not None and preco_piso is not None and preco_piso > 0:
            pct_sobre_piso = round((preco / preco_piso - 1) * 100, 2)
        else:
            pct_sobre_piso = None

        produtos.append({
            "produto_id": int(linha["produto_id"]),
            "nome": linha["nome"],
            "url": linha["url"],
            "marca": linha["marca"],
            "origem": linha["origem"],
            "torra": linha["torra"],
            "processo": linha["processo"],
            "peso_g": peso_g,
            "ativo": bool(linha["ativo"]),
            "ultima_visao": _para_brt(linha["ultima_visao"]),
            "preco": preco,
            "preco_original": preco_original,
            "em_promocao": bool(linha["em_promocao"]),
            "data_coleta": linha["data_coleta"],
            "atualizado_em": data_coleta,
            "preco_por_kg": preco_por_kg,
            "preco_referencia": preco_referencia,
            "data_referencia": data_referencia,
            "referencia_e_primeira": referencia_e_primeira,
            "variacao_pct": variacao_pct,
            "preco_piso": preco_piso,
            "pct_sobre_piso": pct_sobre_piso,
            "primeira_visao": primeira_visao,
        })
    return produtos


def ultima_por_dia(historico: list[dict]) -> list[dict]:
    """Uma linha por dia (horário de Brasília): a última coleta de cada data."""
    if not historico:
        return []
    ordenado = sorted(historico, key=lambda item: item["data_local"])
    por_dia: dict[date, dict] = {}
    for item in ordenado:
        por_dia[item["data_local"].date()] = item
    return [por_dia[dia] for dia in sorted(por_dia)]


def _normalizar_ponto(linha) -> dict:
    data_local = _para_brt(linha["data_coleta"])
    preco_original = float(linha["preco_original"]) if linha["preco_original"] is not None else None
    return {
        "data_coleta": linha["data_coleta"],
        "data_local": data_local,
        "data": data_local.strftime("%Y-%m-%d") if data_local is not None else "",
        "preco": float(linha["preco"]),
        "preco_original": preco_original,
        "em_promocao": bool(linha["em_promocao"]),
    }


def carregar_historico(produto_id: int, engine: Engine | None = None) -> list[dict]:
    eng, criado = _com_engine(engine)
    try:
        with eng.connect() as con:
            linhas = con.execute(
                text(CONSULTA_HISTORICO), {"produto_id": produto_id}
            ).mappings().all()
    finally:
        if criado:
            eng.dispose()
    return [_normalizar_ponto(linha) for linha in linhas]


def carregar_historicos_diarios(engine: Engine | None = None) -> dict[int, list[dict]]:
    """Histórico diário (última coleta BRT do dia) de todos os produtos em 1 query."""
    eng, criado = _com_engine(engine)
    try:
        with eng.connect() as con:
            linhas = con.execute(text(CONSULTA_HISTORICO_TODOS)).mappings().all()
    finally:
        if criado:
            eng.dispose()

    bruto: dict[int, list[dict]] = defaultdict(list)
    for linha in linhas:
        bruto[int(linha["produto_id"])].append(_normalizar_ponto(linha))
    return {pid: ultima_por_dia(pontos) for pid, pontos in bruto.items()}


def dias_por_produto(engine: Engine | None = None) -> dict[int, int]:
    """Dias distintos (horário de Brasília) com coleta, agregados no SQLite."""
    eng, criado = _com_engine(engine)
    try:
        with eng.connect() as con:
            linhas = con.execute(text(CONSULTA_DIAS)).mappings().all()
    finally:
        if criado:
            eng.dispose()
    return {int(linha["produto_id"]): int(linha["dias"]) for linha in linhas}


def carregar_coletas(limite: int = 20, engine: Engine | None = None) -> list[dict]:
    eng, criado = _com_engine(engine)
    try:
        with eng.connect() as con:
            linhas = con.execute(
                text(CONSULTA_COLETAS), {"limite": limite}
            ).mappings().all()
    finally:
        if criado:
            eng.dispose()

    return [
        {
            "id": int(linha["id"]),
            "iniciada_em": linha["iniciada_em"],
            "finalizada_em": linha["finalizada_em"],
            "iniciada_local": _para_brt(linha["iniciada_em"]),
            "finalizada_local": _para_brt(linha["finalizada_em"]),
            "paginas": int(linha["paginas"]),
            "requisicoes": int(linha["requisicoes"]),
            "itens_vistos": int(linha["itens_vistos"]),
            "itens_gravados": int(linha["itens_gravados"]),
            "status": linha["status"],
            "mensagem": linha["mensagem"],
        }
        for linha in linhas
    ]


def cards(produtos: list[dict], *, top: int = 5, dias_novos: int = 3) -> dict[str, list[dict]]:
    """Blocos da visão geral: cada chave é uma lista pronta para o site."""
    ativos = [p for p in produtos if p.get("ativo")]
    if not ativos:
        return {chave: [] for chave in ("quedas", "altas", "perto_piso", "promocoes", "novidades")}

    com_variacao = [p for p in ativos if p.get("variacao_pct") is not None]
    quedas = sorted(
        (p for p in com_variacao if p["variacao_pct"] < 0),
        key=lambda p: p["variacao_pct"],
    )[:top]
    altas = sorted(
        (p for p in com_variacao if p["variacao_pct"] > 0),
        key=lambda p: p["variacao_pct"],
        reverse=True,
    )[:top]
    perto_piso = sorted(
        (p for p in ativos if p.get("pct_sobre_piso") is not None),
        key=lambda p: p["pct_sobre_piso"],
    )[:top]
    promocoes = sorted(
        (p for p in ativos if p.get("em_promocao")),
        key=lambda p: (p.get("preco_por_kg") is None, p.get("preco_por_kg") or 0.0),
    )

    datas_atuais = [p["atualizado_em"] for p in ativos if p.get("atualizado_em") is not None]
    novidades: list[dict] = []
    if datas_atuais:
        referencia = max(datas_atuais)
        corte = referencia - timedelta(days=dias_novos)
        novidades = sorted(
            (
                p for p in ativos
                if p.get("primeira_visao") is not None and p["primeira_visao"] >= corte
            ),
            key=lambda p: p["primeira_visao"],
            reverse=True,
        )

    return {
        "quedas": quedas,
        "altas": altas,
        "perto_piso": perto_piso,
        "promocoes": promocoes,
        "novidades": novidades,
    }


def resumo(produtos: list[dict], coletas: list[dict]) -> dict:
    """Números do topo do painel."""
    ativos = [p for p in produtos if p.get("ativo")]
    com_preco = [p for p in ativos if p.get("preco") is not None]
    kgs = [p["preco_por_kg"] for p in com_preco if p.get("preco_por_kg") is not None]
    com_var = [p for p in com_preco if p.get("variacao_pct") is not None]

    maior_queda = min(com_var, key=lambda p: p["variacao_pct"]) if com_var else None
    maior_alta = max(com_var, key=lambda p: p["variacao_pct"]) if com_var else None
    ultima = coletas[0] if coletas else None

    return {
        "produtos": len(produtos),
        "ativos": len(ativos),
        "inativos": len(produtos) - len(ativos),
        "promocoes": sum(1 for p in com_preco if p.get("em_promocao")),
        "preco_por_kg_mediano": round(float(statistics.median(kgs)), 2) if kgs else None,
        "ultima_coleta": ultima["iniciada_local"] if ultima else None,
        "ultimo_status": ultima["status"] if ultima else None,
        "ultima_mensagem": ultima["mensagem"] if ultima else None,
        "maior_queda": (
            (maior_queda["nome"], maior_queda["variacao_pct"])
            if maior_queda is not None else None
        ),
        "maior_alta": (
            (maior_alta["nome"], maior_alta["variacao_pct"])
            if maior_alta is not None else None
        ),
    }
