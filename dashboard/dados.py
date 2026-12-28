"""Camada de dados do dashboard.

Regra: aqui é **somente leitura**. O painel nunca escreve no banco — quem
escreve é o scraper (`python -m scrapers.santa_luzia`). A garantia é de
política: nenhuma função deste módulo emite comandos de escrita (há um teste
que varre este arquivo por isso:
`tests/test_dashboard_dados.py::test_dashboard_nao_escreve`).

A connection string vem da variável de ambiente `DATABASE_URL`, resolvida por
`scrapers/base.py` (SQLite em produção).

A variação compara o preço atual com a **última coleta de pelo menos 7 dias
atrás** (ou com a primeira aparição, para cafés mais novos), calculada em SQL
antes do filtro do snapshot mais recente. Se o filtro viesse antes, cada
produto apareceria uma única vez e não haveria com o que comparar — sem erro
nenhum (ver AGENTS.md §6).
"""

from __future__ import annotations

import threading
from datetime import timedelta
from zoneinfo import ZoneInfo

import pandas as pd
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

CONSULTA_DIAS = """
SELECT produto_id, data_coleta FROM precos
"""

CONSULTA_COLETAS = """
SELECT id, iniciada_em, finalizada_em, paginas, requisicoes,
       itens_vistos, itens_gravados, status, mensagem
FROM coletas
ORDER BY id DESC
LIMIT :limite
"""


_ENGINE_PADRAO: Engine | None = None
_ENGINE_URL: str | None = None
_ENGINE_LOCK = threading.Lock()


def criar_engine(url: str | None = None) -> Engine:
    """Engine de leitura reutilizada pelo painel (um por processo/URL).

    Criar um Engine a cada consulta abria uma conexão SQLite que ficava retida
    no pool (o listener de PRAGMAs de `base.criar_engine` impede o descarte),
    acumulando RSS e file descriptors ao longo do uptime. O painel lê sempre o
    mesmo arquivo; um único engine é thread-safe para as threads do waitress.
    Se a URL mudar (testes), o engine anterior é descartado.
    """
    global _ENGINE_PADRAO, _ENGINE_URL
    destino = (url or "").strip() or base.database_url()
    with _ENGINE_LOCK:
        if _ENGINE_PADRAO is None or _ENGINE_URL != destino:
            if _ENGINE_PADRAO is not None:
                _ENGINE_PADRAO.dispose()
            _ENGINE_PADRAO = base.criar_engine(destino)
            _ENGINE_URL = destino
        return _ENGINE_PADRAO


def _localizar(serie: pd.Series) -> pd.Series:
    """UTC (como está no banco) -> horário de Brasília."""
    return pd.to_datetime(serie, utc=True).dt.tz_convert(FUSO)


def formatar_brl(valor: float | None) -> str:
    """1.234.56 -> 'R$ 1.234,56'."""
    if valor is None or pd.isna(valor):
        return "—"
    return "R$ " + f"{valor:,.2f}".replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def formatar_pct(valor: float | None) -> str:
    """Variação percentual com seta e vírgula decimal: -20.0 -> '▼ -20,00%'.

    A seta é o sinal visual que texto puro não dá: numa tabela de 50+ linhas,
    "+3%" e "-3%" se confundem.
    """
    if valor is None or pd.isna(valor):
        return "—"
    numero = f"{abs(valor):.2f}".replace(".", ",")
    if valor > 0:
        return f"▲ +{numero}%"
    if valor < 0:
        return f"▼ -{numero}%"
    return f"{numero}%"


def formatar_peso(peso_g: float | None) -> str:
    """250 -> '250g', 1000 -> '1kg', 1500 -> '1,5kg'; None/NaN -> texto explicativo.

    Sem isso, `f"{float('nan')}g"` imprime literalmente "nang" na tela.
    """
    if peso_g is None or pd.isna(peso_g):
        return "peso não informado"
    valor = float(peso_g)
    if valor < 1000:
        return f"{valor:g}g"
    return f"{valor / 1000:g}".replace(".", ",") + "kg"


def _na_faixa(serie: pd.Series, faixa: tuple[float, float] | None) -> pd.Series:
    """Máscara de faixa que **não descarta** valor desconhecido (`NaN`).

    `Series.between` devolve `False` para `NaN`, então um produto sem peso
    (R$/kg desconhecido) desaparecia de todas as abas mesmo com o slider na
    faixa completa. Desconhecido não é "fora da faixa".
    """
    if faixa is None:
        return pd.Series(True, index=serie.index)
    return serie.isna() | serie.between(*faixa)


def opcoes_produto(produtos: pd.DataFrame) -> list[tuple[int, str]]:
    """(produto_id, rótulo) do seletor do gráfico — com peso e nunca repetido.

    `nome` não é único no schema (a chave é a `url`); na listagem real há dois
    pares de homônimos. O peso entra em **todo** rótulo porque o mesmo café é
    vendido em 250 g e 1 kg com nome idêntico ou quase; sem ele, escolher no
    seletor é adivinhação. Se nome e peso ainda colidirem, o sufixo `#id`
    fecha o empate.
    """
    rotulos = []
    for _, linha in produtos.iterrows():
        peso = formatar_peso(linha["peso_g"])
        rotulos.append(f"{linha['nome']} · {peso}" if peso != "peso não informado"
                       else linha["nome"])
    repetidos = {r for r in rotulos if rotulos.count(r) > 1}  # mesmo nome e mesmo peso
    ids = [int(i) for i in produtos["produto_id"]]
    return [
        (pid, f"{rotulo} · #{pid}" if rotulo in repetidos else rotulo)
        for pid, rotulo in zip(ids, rotulos)
    ]


def filtrar(
    produtos: pd.DataFrame,
    *,
    busca: str = "",
    marcas: list[str] | None = None,
    pesos: list[int] | None = None,
    faixa_preco: tuple[float, float] | None = None,
    faixa_kg: tuple[float, float] | None = None,
    so_promo: bool = False,
) -> pd.DataFrame:
    """Aplica os filtros da sidebar. Vive aqui (e não no `app.py`) para ser testável."""
    filtrado = produtos
    if busca:
        # regex=False: a busca é texto literal; sem isso, "(" ou "+" derrubam a página
        filtrado = filtrado[filtrado["nome"].str.contains(busca, case=False, na=False, regex=False)]
    if marcas:
        filtrado = filtrado[filtrado["marca"].isin(marcas)]
    if pesos:
        filtrado = filtrado[filtrado["peso_g"].isin(pesos)]
    filtrado = filtrado[_na_faixa(filtrado["preco"], faixa_preco)]
    filtrado = filtrado[_na_faixa(filtrado["preco_por_kg"], faixa_kg)]
    if so_promo:
        filtrado = filtrado[filtrado["em_promocao"]]
    return filtrado


def carregar_produtos(engine: Engine | None = None) -> pd.DataFrame:
    """Um registro por produto com o preço atual e a variação contra a coleta anterior."""
    engine = engine or criar_engine()
    with engine.connect() as con:
        df = pd.read_sql_query(text(CONSULTA_ATUAL), con)

    if df.empty:
        return df

    df["preco_por_kg"] = (df["preco"] / df["peso_g"] * 1000).round(2)
    # Referência = última coleta com pelo menos 7 dias (ou a primeira aparição,
    # para cafés mais novos). Quando a referência é a própria coleta atual —
    # produto com uma coleta só —, não há variação a medir.
    mesma_coleta = df["data_referencia"].isna() | (df["data_referencia"] == df["data_coleta"])
    df.loc[mesma_coleta, ["preco_referencia", "data_referencia"]] = pd.NA
    # referência == primeira aparição: café novo, compara "desde que apareceu"
    df["referencia_e_primeira"] = (
        df["data_referencia"].notna()
        & (pd.to_datetime(df["data_referencia"], utc=True)
           == pd.to_datetime(df["primeira_visao"], utc=True))
    )
    tem_referencia = df["preco_referencia"].notna() & (df["preco_referencia"] > 0)
    df["variacao_pct"] = pd.NA
    df.loc[tem_referencia, "variacao_pct"] = (
        100 * (df.loc[tem_referencia, "preco"] - df.loc[tem_referencia, "preco_referencia"])
        / df.loc[tem_referencia, "preco_referencia"]
    ).round(2)
    # quanto o preço de hoje está acima do menor preço já registrado para o produto
    com_piso = df["preco_piso"] > 0
    df["pct_sobre_piso"] = pd.NA
    df.loc[com_piso, "pct_sobre_piso"] = (
        (df.loc[com_piso, "preco"] / df.loc[com_piso, "preco_piso"] - 1) * 100
    ).round(2)
    # `pd.NA` deixa a coluna como object; sem o cast, `nsmallest`/ordenação numérica falham
    df["variacao_pct"] = pd.to_numeric(df["variacao_pct"], errors="coerce")
    df["pct_sobre_piso"] = pd.to_numeric(df["pct_sobre_piso"], errors="coerce")
    df["em_promocao"] = df["em_promocao"].astype(bool)
    df["ativo"] = df["ativo"].astype(bool)
    df["atualizado_em"] = _localizar(df["data_coleta"])
    df["primeira_visao"] = _localizar(df["primeira_visao"])
    return df


def carregar_historico(produto_id: int, engine: Engine | None = None) -> pd.DataFrame:
    engine = engine or criar_engine()
    with engine.connect() as con:
        df = pd.read_sql_query(text(CONSULTA_HISTORICO), con, params={"produto_id": produto_id})
    if df.empty:
        return df
    df["data_local"] = _localizar(df["data_coleta"])
    df["em_promocao"] = df["em_promocao"].astype(bool)
    return df


def ultima_por_dia(historico: pd.DataFrame) -> pd.DataFrame:
    """Uma linha por dia: a última coleta de cada dia (por `data_local`).

    Substitui o antigo filtro "hora == 20": esconde as coletas das 08h do
    histórico antigo e continua correto quando uma coleta atrasa (ex.: 21h) ou
    quando uma run manual de recuperação roda fora do horário.
    """
    if historico.empty:
        return historico
    ordenado = historico.sort_values("data_local")
    return ordenado.groupby(ordenado["data_local"].dt.date).tail(1)


def dias_por_produto(engine: Engine | None = None) -> dict[int, int]:
    """Dias distintos (horário de Brasília) com coleta, por produto_id.

    Alimenta o filtro do seletor de evolução: só entra quem tem ≥ 2 dias,
    a mesma régua de `ultima_por_dia` + o mínimo de duas linhas do gráfico.
    """
    engine = engine or criar_engine()
    with engine.connect() as con:
        df = pd.read_sql_query(text(CONSULTA_DIAS), con)
    if df.empty:
        return {}
    dias = _localizar(df["data_coleta"]).dt.date
    contagem = df.assign(dia=dias).groupby("produto_id")["dia"].nunique()
    return {int(pid): int(n) for pid, n in contagem.items()}


def agregar_periodo(historico: pd.DataFrame, granularidade: str) -> pd.DataFrame:
    """Média de `preco`/`preco_kg` por dia, semana ou mês.

    Na granularidade "Dia" o período vira `date` (sem hora), para o eixo não
    exibir hora/segundo. O fuso já vem em Brasília; retirá-lo antes de virar
    período evita o aviso de "drop timezone" do pandas.
    """
    regra = {"Dia": "D", "Semana": "W", "Mês": "M"}[granularidade]
    com_periodo = historico.assign(
        periodo=historico["data_local"].dt.tz_localize(None).dt.to_period(regra).dt.start_time
    )
    agregado = com_periodo.groupby("periodo")[["preco", "preco_kg"]].mean().reset_index()
    # `em_promocao` é booleana: média de flag não significa nada. O período
    # entra como promoção se **qualquer** dia dele estiver (any) — é o que o
    # gráfico usa para marcar os pontos em oferta.
    if "em_promocao" in com_periodo:
        promo = com_periodo.groupby("periodo")["em_promocao"].any().reset_index()
        agregado = agregado.merge(promo, on="periodo")
    if granularidade == "Dia":
        agregado["periodo"] = agregado["periodo"].dt.date
    return agregado


def carregar_coletas(limite: int = 20, engine: Engine | None = None) -> pd.DataFrame:
    engine = engine or criar_engine()
    with engine.connect() as con:
        df = pd.read_sql_query(text(CONSULTA_COLETAS), con, params={"limite": limite})
    if df.empty:
        return df
    df["iniciada_local"] = _localizar(df["iniciada_em"])
    df["finalizada_local"] = _localizar(df["finalizada_em"])
    return df


def dias_com_coleta_ok(coletas: pd.DataFrame, janela: int = 7) -> int:
    """Quantos dos últimos `janela` dias tiveram coleta com status `ok`.

    A coluna existe para o card de confiabilidade: uma coleta que falhou um dia
    não aparece em nenhum outro lugar do painel.
    """
    if coletas.empty or "status" not in coletas:
        return 0
    ok = coletas[coletas["status"] == "ok"]
    if ok.empty:
        return 0
    referencia = coletas["iniciada_local"].max().date()
    corte = referencia - timedelta(days=janela - 1)
    return int(ok[ok["iniciada_local"].dt.date >= corte]["iniciada_local"].dt.date.nunique())


def cards(produtos: pd.DataFrame, *, top: int = 5, dias_novos: int = 3) -> dict[str, pd.DataFrame]:
    """Blocos da visão geral: cada chave é um DataFrame pronto para virar card.

    Vive aqui (e não no `app.py`) para ser testável — a mesma razão de `filtrar`.

    "Novidades" = produto cuja **primeira aparição** (`MIN(preco.data_coleta)`,
    exposta como `primeira_visao`) caiu nos últimos `dias_novos` dias, contados a
    partir da coleta mais recente. Não usamos `criado_em` porque numa migração
    todos os produtos nascem no mesmo dia e o card listaria o catálogo inteiro.
    """
    if produtos.empty:
        vazio = produtos
        return {chave: vazio for chave in ("quedas", "altas", "perto_piso", "promocoes", "novidades")}

    ativos = produtos[produtos["ativo"]]
    com_variacao = ativos[ativos["variacao_pct"].notna()]

    novidades = ativos.iloc[0:0]
    if "primeira_visao" in ativos and ativos["primeira_visao"].notna().any():
        # referência de "hoje" = coleta mais recente (já em Brasília); o
        # data_coleta cru vem do banco como texto, por isso não serve direto
        referencia = (
            ativos["atualizado_em"].max() if "atualizado_em" in ativos
            else pd.to_datetime(ativos["data_coleta"], utc=True).max()
        )
        corte = referencia - pd.Timedelta(days=dias_novos)
        novidades = ativos[ativos["primeira_visao"] >= corte].sort_values(
            "primeira_visao", ascending=False
        )

    return {
        "quedas": com_variacao[com_variacao["variacao_pct"] < 0].nsmallest(top, "variacao_pct"),
        "altas": com_variacao[com_variacao["variacao_pct"] > 0].nlargest(top, "variacao_pct"),
        # 0% = no menor preço já registrado do produto
        "perto_piso": ativos[ativos["pct_sobre_piso"].notna()].nsmallest(top, "pct_sobre_piso"),
        "promocoes": ativos[ativos["em_promocao"]].sort_values("preco_por_kg"),
        "novidades": novidades,
    }


def resumo(df: pd.DataFrame, coletas: pd.DataFrame) -> dict:
    """Números do topo do painel."""
    ativos = df[df["ativo"]] if not df.empty else df
    com_preco = ativos if ativos.empty else ativos[ativos["preco"].notna()]
    quedas = com_preco[com_preco["variacao_pct"].notna()] if not com_preco.empty else com_preco
    maior_queda = quedas.sort_values("variacao_pct").head(1) if not quedas.empty else quedas
    maior_alta = quedas.sort_values("variacao_pct", ascending=False).head(1) if not quedas.empty else quedas
    return {
        "produtos": len(df),
        "ativos": len(ativos),
        "inativos": int((~df["ativo"]).sum()) if not df.empty else 0,
        "promocoes": int(com_preco["em_promocao"].sum()) if not com_preco.empty else 0,
        # mediana, e não média: o R$/kg dos nanolotes distorce a média para cima
        "preco_por_kg_mediano": com_preco["preco_por_kg"].median() if not com_preco.empty else None,
        "dias_ok_7d": dias_com_coleta_ok(coletas),
        "ultima_coleta": coletas["iniciada_local"].iloc[0] if not coletas.empty else None,
        "ultimo_status": coletas["status"].iloc[0] if not coletas.empty else None,
        "maior_queda": (
            (maior_queda["nome"].iloc[0], maior_queda["variacao_pct"].iloc[0])
            if not maior_queda.empty
            else None
        ),
        # o extremo oposto: sem ele o painel só sabe falar de queda de preço
        "maior_alta": (
            (maior_alta["nome"].iloc[0], maior_alta["variacao_pct"].iloc[0])
            if not maior_alta.empty
            else None
        ),
        "sem_variacao": int(com_preco["variacao_pct"].isna().sum()) if not com_preco.empty else 0,
    }
