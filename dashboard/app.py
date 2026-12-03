"""Painel web dos cafés em grãos do Casa Santa Luzia (Flask + htmx + Plotly).

Rode com:
    python -m dashboard.app        # http://127.0.0.1:8401

O painel lê o SQLite em modo somente leitura — quem escreve é o scraper
(`python -m scrapers.santa_luzia`, timer systemd às 8h na VPS). Em produção a
entrada pública é o túnel Cloudflare → Caddy → esta porta (AGENTS.md §3).

Sem cache de consulta: o SQLite local responde em ~34 ms e recarregar a página
relê o banco (diferente do cache de 1 h que o Streamlit tinha). Os filtros
vivem na query string e o htmx troca só os fragmentos `#tabela` e `#evolucao`;
cada fragmento é endereçável por URL, o que torna tudo testável com
`app.test_client()` e navegável sem JavaScript (a página completa já vem
pronta do servidor).
"""

from __future__ import annotations

import math
from datetime import datetime
from urllib.parse import urlencode

import pandas as pd
import plotly.express as px
import plotly.offline
from flask import Flask, Response, render_template, request
from markupsafe import Markup
from markupsafe import escape as esc

from dashboard import dados
from scrapers import base

app = Flask(__name__)
app.jinja_env.filters["brl"] = dados.formatar_brl
app.jinja_env.filters["pct"] = dados.formatar_pct
app.jinja_env.filters["peso"] = dados.formatar_peso

# plotly.js embutido na versão do pacote instalado — nada de CDN de terceiros
# no runtime nem blob de 4,8 MB no git. Computado uma vez no import.
PLOTLY_JS = plotly.offline.get_plotlyjs()

ORDEM_COLUNAS = {"Variação": "variacao_pct", "Preço": "preco", "R$/kg": "preco_por_kg",
                 "Peso": "peso_g", "Nome": "nome"}
GRANULARIDADES = ("Dia", "Semana", "Mês")


# ---------------------------------------------------------------------------
# Parser de filtros (query string)
# ---------------------------------------------------------------------------

def _num(args, nome: str) -> float | None:
    """Número do query string; ausente/vazio/inválido -> None."""
    texto = args.get(nome, "").strip()
    if not texto:
        return None
    try:
        return float(texto)
    except ValueError:
        return None


def _faixa(args, prefixo: str) -> tuple[float, float] | None:
    """Faixa `{prefixo}_min`/`{prefixo}_max`.

    Mesma semântica do antigo `_faixa_slider`: faixa degenerada (min == max)
    **desliga** o filtro — não há faixa a escolher. Um lado só vira meia-reta.
    Os NaN continuam preservados por `dados._na_faixa`.
    """
    minimo, maximo = _num(args, f"{prefixo}_min"), _num(args, f"{prefixo}_max")
    if minimo is None and maximo is None:
        return None
    if minimo is not None and maximo is not None:
        return None if minimo == maximo else (minimo, maximo)
    if minimo is not None:
        return (minimo, math.inf)
    return (-math.inf, maximo)


def _pesos(args) -> list[int]:
    pesos = []
    for valor in args.getlist("peso"):
        try:
            pesos.append(int(float(valor)))
        except ValueError:
            continue  # query string adulterada: ignora o item, não derruba a página
    return pesos


def _filtros(args) -> dict:
    """Parser único dos filtros, compartilhado por `/tabela` e `/evolucao`."""
    return {
        "busca": args.get("busca", "").strip(),
        "marcas": args.getlist("marca"),
        "pesos": _pesos(args),
        "faixa_preco": _faixa(args, "preco"),
        "faixa_kg": _faixa(args, "kg"),
        "so_promo": args.get("promo") == "1",
    }


def _faixas_invertidas(args) -> list[str]:
    """Avisos para faixa mínimo > máximo.

    `between(min, max)` devolve False para todo mundo, então a tabela fica
    vazia com "Nenhum produto no filtro atual." — a tela culpa os dados por um
    erro de digitação no formulário.
    """
    avisos = []
    for prefixo, rotulo in (("preco", "preço"), ("kg", "R$/kg")):
        faixa = _faixa(args, prefixo)
        if (faixa is not None and math.isfinite(faixa[0]) and math.isfinite(faixa[1])
                and faixa[0] > faixa[1]):
            avisos.append(f"Faixa de {rotulo} invertida (mínimo maior que o máximo): "
                          "nenhum produto pode aparecer.")
    return avisos


# ---------------------------------------------------------------------------
# Carga de dados
# ---------------------------------------------------------------------------

def _detalhe_erro(erro: BaseException) -> str:
    """Desce a cadeia de exceções até o erro do driver.

    `str` do wrapper do pandas despeja a query inteira e um link de docs na
    tela; o que serve ao usuário é o erro do sqlite3 ("no such table: produtos").
    """
    atual: BaseException | None = erro
    visto: set[int] = set()
    while atual is not None and id(atual) not in visto:
        visto.add(id(atual))
        orig = getattr(atual, "orig", None)
        if orig is not None:
            return str(orig)
        atual = atual.__cause__ or atual.__context__
    return str(erro).splitlines()[0]


def _carregar():
    """(produtos, coletas, erro) — falha de banco vira mensagem, nunca traceback."""
    try:
        produtos = dados.carregar_produtos()
        coletas = dados.carregar_coletas()
    except base.ConfiguracaoAusente as erro:
        return None, None, (str(erro), "Na VPS, DATABASE_URL vem de "
                                       "~/.config/coffee-monitor/env; localmente, exporte a variável ou use .env.")
    except Exception as erro:  # noqa: BLE001 - painel fora do ar não pode ser página branca
        return None, None, (f"Não consegui ler o banco: {_detalhe_erro(erro)}", "")
    return produtos, coletas, None


def _filtrar_seguro(args):
    """(ativos, filtrado, erro) para os fragmentos htmx."""
    produtos, _coletas, erro = _carregar()
    if erro:
        return None, None, erro[0]
    ativos = produtos[produtos["ativo"]]
    return ativos, dados.filtrar(ativos, **_filtros(args)), None


# ---------------------------------------------------------------------------
# Blocos de exibição (portados do app Streamlit)
# ---------------------------------------------------------------------------

def _classe_variacao(valor) -> str:
    """Classe CSS da variação: verde p/ queda, vermelho p/ alta (de quem compra)."""
    if valor is None or pd.isna(valor) or valor == 0:
        return ""
    return "queda" if valor < 0 else "alta"


def _fmt_piso(valor) -> str:
    """pct_sobre_piso como texto; no piso é "no piso", não "+0,00%".

    0,00% parece uma medição (e o próprio painel esmaece var-zero): quem está
    no menor preço já registrado deve ler exatamente isso.
    """
    if valor is None or pd.isna(valor):
        return "—"
    if abs(valor) < 0.005:
        return "no piso"
    return f"{valor:+.2f}".replace(".", ",") + "%"


def _tempo_relativo(quando) -> str:
    """'há 3 h' ao lado da data absoluta — a distância é a pergunta de quem olha."""
    if quando is None or pd.isna(quando):
        return ""
    minutos = int((datetime.now(dados.FUSO) - quando).total_seconds() // 60)
    if minutos < 1:
        return "agora"
    if minutos < 60:
        return f"há {minutos} min"
    horas = minutos // 60
    if horas < 48:
        return f"há {horas} h"
    return f"há {horas // 24} dias"


def _status(coletas: pd.DataFrame, resumo: dict) -> dict:
    if coletas.empty:
        return {"vazio": True, "ok": False, "quando": "", "relativo": "",
                "status": "", "mensagem": ""}
    ultima = resumo["ultima_coleta"]
    ok = resumo["ultimo_status"] == "ok"
    detalhe = coletas.iloc[0].get("mensagem")
    return {
        "vazio": False,
        "quando": ultima.strftime("%d/%m/%Y %H:%M") if ultima is not None else "—",
        "relativo": _tempo_relativo(ultima),
        "ok": ok,
        "status": resumo["ultimo_status"],
        "mensagem": detalhe if isinstance(detalhe, str) and detalhe.strip() else "",
    }


def _extremo(extremo: tuple[str, float] | None, sinal: int, vazio: str) -> dict:
    """KPI de extremo (maior queda / maior alta): sem valor no sinal pedido, "—".

    "0,00%" fingiria uma medição real; é o motivo de este bloco existir.
    """
    if extremo is None:
        return {"valor": "—", "ajuda": "Precisa de pelo menos duas coletas", "nome": ""}
    nome, variacao = extremo
    if (sinal < 0 and variacao < 0) or (sinal > 0 and variacao > 0):
        return {"valor": dados.formatar_pct(variacao), "ajuda": nome, "nome": nome}
    return {"valor": "—", "ajuda": vazio, "nome": ""}


def _kpis(resumo: dict) -> list[dict]:
    queda = _extremo(resumo["maior_queda"], sinal=-1,
                     vazio="Nenhum preço caiu nos últimos 7 dias")
    alta = _extremo(resumo["maior_alta"], sinal=+1,
                    vazio="Nenhum preço subiu nos últimos 7 dias")
    # "—" sem explicação é um mistério; o motivo ficava só no `title`, que não
    # existe em touch. Vira texto pequeno embaixo do valor.
    for k in (queda, alta):
        k["ajuda_visivel"] = k["ajuda"] if k["valor"] == "—" else ""
    return [
        {"id": "ativos", "rotulo": "Produtos ativos", "valor": str(resumo["ativos"]), "ajuda": ""},
        {"id": "promocoes", "rotulo": "Em promoção", "valor": str(resumo["promocoes"]), "ajuda": ""},
        {"id": "kg_mediano", "rotulo": "R$/kg mediano",
         "valor": dados.formatar_brl(resumo["preco_por_kg_mediano"]),
         "ajuda": "Mediana do preço por quilo; a média seria distorcida pelos nanolotes"},
        {"id": "maior_queda", "rotulo": "Maior queda", **queda},
        {"id": "maior_alta", "rotulo": "Maior alta", **alta},
        {"id": "inativos", "rotulo": "Fora da listagem", "valor": str(resumo["inativos"]),
         "ajuda": "Produtos que já não aparecem na categoria"},
    ]


def _card(titulo: str, itens: list[dict], vazio: str, limite: int = 5) -> dict:
    """Um bloco da visão geral: título, até `limite` itens acionáveis e aviso quando vazio.

    Cada item é `{"url", "nome", "destaque", "detalhe"}` — o nome vira link da
    loja no template. O corte importa: num catálogo recém-migrado o card de
    novidades casaria com os 51 produtos e empurraria o resto da página para
    fora da tela.
    """
    return {
        "titulo": titulo,
        "itens": itens[:limite],
        "mais": max(0, len(itens) - limite),
        "vazio": vazio if not itens else "",
    }


def _item_base(l) -> dict:
    """Url + nome com peso, iguais nos três tipos de item de card."""
    return {"url": l["url"], "nome": f'{l["nome"]} ({dados.formatar_peso(l["peso_g"])})'}


def _itens_variacoes(df: pd.DataFrame) -> list[dict]:
    return [
        {**_item_base(l),
         "destaque": Markup(f'<span class="{_classe_variacao(l["variacao_pct"])}">'
                            f'{esc(dados.formatar_pct(l["variacao_pct"]))}</span>'),
         "detalhe": Markup(f'{esc(dados.formatar_brl(l["preco_referencia"]))} → '
                           f'<strong>{esc(dados.formatar_brl(l["preco"]))}</strong>')}
        for _, l in df.iterrows()
    ]


def _itens_piso(df: pd.DataFrame) -> list[dict]:
    itens = []
    for _, l in df.iterrows():
        desvio = l["pct_sobre_piso"]
        # 0% significa "está no menor preço já registrado": dizer "0,00% acima" é estranho
        destaque = (Markup('no <strong>piso histórico</strong>')
                    if pd.isna(desvio) or abs(desvio) < 0.005
                    else Markup(f'<strong>{esc(dados.formatar_pct(desvio))}</strong> acima do piso'))
        itens.append({**_item_base(l), "destaque": destaque,
                      "detalhe": Markup(esc(dados.formatar_brl(l["preco"])))})
    return itens


def _cards_visao(produtos: pd.DataFrame) -> list[dict]:
    """Os cinco cards globais (catálogo inteiro, não filtrados).

    O antigo card "Última coleta" saiu: duplicava a barra de status e o log
    journalctl migrou para o rodapé (base.html).
    """
    blocos = dados.cards(produtos)
    promocoes = [
        {**_item_base(l),
         "destaque": Markup(f'<span class="badge-promo">'
                            f'{100 * (1 - l["preco"] / l["preco_original"]):.0f}% off</span>'),
         "detalhe": Markup(f'de {esc(dados.formatar_brl(l["preco_original"]))} por '
                           f'<strong>{esc(dados.formatar_brl(l["preco"]))}</strong> · '
                           f'{esc(dados.formatar_brl(l["preco_por_kg"]))}/kg')}
        for _, l in blocos["promocoes"].iterrows()
    ]
    novidades = [
        {**_item_base(l),
         "destaque": Markup(f'<strong>{esc(dados.formatar_brl(l["preco"]))}</strong>'),
         "detalhe": Markup(f'apareceu em {l["primeira_visao"]:%d/%m/%Y}')}
        for _, l in blocos["novidades"].iterrows()
    ]
    return [
        _card("Maiores quedas", _itens_variacoes(blocos["quedas"]),
              "Nenhuma queda nos últimos 7 dias."),
        _card("Maiores altas", _itens_variacoes(blocos["altas"]),
              "Nenhuma alta nos últimos 7 dias."),
        _card("Mais perto do piso", _itens_piso(blocos["perto_piso"]),
              "Sem histórico suficiente para calcular o piso."),
        _card(f"Promoções ativas ({len(blocos['promocoes'])})", promocoes,
              "Nenhum produto com preço de lista acima do preço atual."),
        _card("Novidades (últimos 3 dias)", novidades,
              "Nenhum produto novo na listagem nos últimos 3 dias."),
    ]


def _controles(ativos: pd.DataFrame) -> dict:
    """Opções do formulário de filtros, derivadas dos ativos (como no app antigo).

    Cada opção carrega a contagem de produtos que ela devolve — checkbox sem
    número é tentativa e erro.
    """
    contagem_marca = ativos["marca"].value_counts()
    marcas = [(m, int(contagem_marca[m])) for m in sorted(contagem_marca.index)]
    por_rotulo = {dados.formatar_peso(p): p for p in ativos["peso_g"].dropna().unique()}
    contagem_peso = ativos["peso_g"].value_counts()
    pesos = [(por_rotulo[r], r, int(contagem_peso.get(por_rotulo[r], 0))) for r in sorted(por_rotulo)]
    limites: dict[str, tuple[str, str]] = {}
    if not ativos.empty:
        limites["preco"] = (f"{ativos['preco'].min():.0f}", f"{ativos['preco'].max():.0f}")
        com_kg = ativos["preco_por_kg"].dropna()
        if not com_kg.empty:
            limites["kg"] = (f"{com_kg.min():.0f}", f"{com_kg.max():.0f}")
    return {"marcas": marcas, "pesos": pesos, "limites": limites}


# ---------------------------------------------------------------------------
# Fragmentos: tabela e evolução
# ---------------------------------------------------------------------------

def _url_tabela(args, ordenar: str) -> str:
    """Link de ordenação: repete os filtros e inverte o sentido na coluna ativa."""
    atual = args.get("ordenar") or "Variação"
    direcao = args.get("direcao") or "desc"
    nova = ("asc" if direcao == "desc" else "desc") if atual == ordenar else \
        ("asc" if ordenar == "Nome" else "desc")
    par = args.to_dict(flat=False)
    par["ordenar"] = [ordenar]
    par["direcao"] = [nova]
    return "/tabela?" + urlencode(par, doseq=True)


def _contexto_tabela(filtrado: pd.DataFrame, ativos: pd.DataFrame, args) -> dict:
    rotulo = args.get("ordenar")
    ordenar = rotulo if rotulo in ORDEM_COLUNAS else "Variação"
    direcao = "asc" if args.get("direcao") == "asc" else "desc"
    visao = filtrado.assign(variacao_txt=filtrado["variacao_pct"].map(dados.formatar_pct))
    ordenado = visao.sort_values(ORDEM_COLUNAS[ordenar], ascending=direcao == "asc",
                                 na_position="last")
    linhas = [
        {
            "id": int(l["produto_id"]),
            "url": l["url"],
            "nome": l["nome"],
            "marca": l["marca"] or "—",
            "peso": dados.formatar_peso(l["peso_g"]),
            "preco": dados.formatar_brl(l["preco"]),
            "referencia": dados.formatar_brl(l["preco_referencia"]),
            "variacao": l["variacao_txt"],
            "classe": _classe_variacao(l["variacao_pct"]),
            "piso": _fmt_piso(l["pct_sobre_piso"]),
            "kg": dados.formatar_brl(l["preco_por_kg"]),
            "promo": bool(l["em_promocao"]),
        }
        for _, l in ordenado.iterrows()
    ]

    def coluna(rotulo_coluna: str, chave: str | None = None) -> dict:
        if chave is None:  # coluna fixa (não ordenável)
            return {"titulo": rotulo_coluna}
        url = _url_tabela(args, chave)
        ativa = chave == ordenar
        return {"titulo": rotulo_coluna, "url": url, "ativa": ativa,
                "seta": (" ↑" if direcao == "asc" else " ↓") if ativa else ""}

    cabecalhos = [
        coluna("Produto", "Nome"),
        coluna("Marca"),
        coluna("Peso", "Peso"),
        coluna("Preço", "Preço"),
        coluna("Preço de referência"),
        {**coluna("Variação", "Variação"),
         "ajuda": "Contra a coleta de até 7 dias atrás (ou a primeira aparição, para cafés novos)"},
        {"titulo": "Acima do piso",
         "ajuda": "Quanto o preço atual está acima do menor preço já registrado deste produto "
                  "(o piso inclui preços promocionais)"},
        coluna("R$/kg", "R$/kg"),
        coluna("Promo"),
    ]
    # Café novo compara com a própria primeira aparição: quando o filtro mistura
    # os dois casos, o caption não pode cravar uma data única.
    janela = ""
    if not filtrado.empty:
        datas = (pd.to_datetime(filtrado["data_referencia"], utc=True)
                 .dt.tz_convert(dados.FUSO).dropna().dt.strftime("%d/%m/%Y").unique())
        com_referencia = filtrado["data_referencia"].notna()
        so_primeira = (com_referencia.any()
                       and filtrado.loc[com_referencia, "referencia_e_primeira"].all())
        if len(datas) == 1 and not so_primeira:
            janela = f"Variação contra a coleta de {datas[0]} (a mais recente com pelo menos 7 dias)."
        elif len(datas) == 1:
            janela = f"Variação desde a primeira aparição ({datas[0]})."
        else:
            janela = ("Variação contra a coleta de até 7 dias atrás; cafés mais novos comparam "
                      "com a primeira aparição.")
    return {"linhas": linhas, "cabecalhos": cabecalhos,
            "n": len(filtrado), "m": len(ativos), "janela": janela,
            "faixas_invertidas": _faixas_invertidas(args),
            # a data da coleta saiu da tabela (era repetida em toda linha); continua
            # visível como caption — o max cobre o caso de filtro que mistura dias
            "padrao_coleta": (None if filtrado.empty
                              else filtrado["atualizado_em"].max().strftime("%d/%m/%Y %H:%M"))}


def _produto_padrao(plotaveis: pd.DataFrame) -> int | None:
    """Café pré-selecionado no gráfico: o de maior movimento de preço.

    O seletor nascia em "Selecione" e a seção abria vazia — a primeira visita
    não mostrava gráfico nenhum. O maior |variação| contra a coleta anterior é
    o que há de mais informativo para abrir.
    """
    if plotaveis.empty:
        return None
    ordenado = (plotaveis.assign(_movimento=plotaveis["variacao_pct"].abs())
                .sort_values(["_movimento", "nome"], ascending=[False, True],
                             na_position="last"))
    return int(ordenado["produto_id"].iloc[0])


def _contexto_evolucao(filtrado: pd.DataFrame, args) -> dict:
    if filtrado.empty:
        return {"vazio": "Nenhum produto no filtro atual.", "opcoes": [], "escolhido": None,
                "granularidade": "Dia", "metrica": "pacote", "sem_peso": False,
                "info": "", "grafico": Markup("")}
    # Um produto por vez.
    ordenados = filtrado.sort_values("nome").reset_index(drop=True)
    # Só entra no seletor quem tem ≥ 2 dias de coleta: é o mínimo para o gráfico.
    dias = dados.dias_por_produto()
    plotaveis = ordenados[ordenados["produto_id"].map(lambda pid: dias.get(int(pid), 0) >= 2)]
    opcoes = dados.opcoes_produto(plotaveis)
    pids = {pid for pid, _ in opcoes}
    pedido = _num(args, "produto_id")
    # seleciona pelo produto_id, não pelo nome: há homônimos na listagem. Sem
    # pedido válido (carga inicial, filtro que exclui o escolhido), abre no de
    # maior movimento em vez de na tela vazia.
    escolhido = (int(pedido) if pedido is not None and math.isfinite(pedido) and int(pedido) in pids
                 else _produto_padrao(plotaveis))

    gran = args.get("granularidade")
    if gran not in GRANULARIDADES:
        gran = "Dia"
    metrica = args.get("metrica") or "pacote"
    if metrica not in ("pacote", "kg"):
        metrica = "pacote"

    ctx = {"vazio": "", "opcoes": opcoes, "escolhido": escolhido, "granularidade": gran,
           "metrica": metrica, "sem_peso": False, "info": "", "grafico": Markup("")}
    if escolhido is None:
        ctx["info"] = "Nenhum café do filtro atual tem duas coletas em dias distintos."
        return ctx

    linha = ordenados[ordenados["produto_id"] == escolhido].iloc[0]
    sem_peso = bool(pd.isna(linha["peso_g"]))
    ctx["sem_peso"] = sem_peso
    if sem_peso:
        metrica = "pacote"
        ctx["metrica"] = metrica

    # Última coleta de cada dia: as coletas das 08h do histórico antigo ficam de
    # fora e uma coleta atrasada não some.
    historico = dados.ultima_por_dia(dados.carregar_historico(escolhido))
    if sem_peso:
        historico = historico.assign(preco_kg=float("nan"))
    else:
        historico = historico.assign(preco_kg=historico["preco"] / linha["peso_g"] * 1000)

    agregado = dados.agregar_periodo(historico, gran)
    coluna = "preco" if metrica == "pacote" else "preco_kg"
    rotulo = "Preço do pacote" if metrica == "pacote" else "Preço por quilo"
    figura = px.line(agregado, x="periodo", y=coluna, markers=True, template="plotly_dark",
                     labels={"periodo": "Data (horário de Brasília)", coluna: rotulo})
    # Linha âmbar da paleta do painel (não o azul default do Plotly). O hover vem
    # de `customdata` formatado por `dados.formatar_brl` — o "%{y:,.2f}" nativo do
    # Plotly sairia em en-US (ponto decimal) e sem o "R$ ".
    # Ponto em dia de promoção vira losango — forma, não cor: verde já significa
    # "o preço caiu" no painel, e o hover diz "promoção" por extenso.
    promo = agregado["em_promocao"] if "em_promocao" in agregado else None
    agregado = agregado.assign(rotulo=[
        dados.formatar_brl(v) + (" · promoção" if promo is not None and bool(promo.iloc[i]) else "")
        for i, v in enumerate(agregado[coluna])
    ])
    figura.update_traces(
        line_color="#f5c07a", line_width=2.5,
        marker=dict(
            color="#f5c07a", line=dict(width=1, color="#1c1917"),
            size=([9 if bool(v) else 7 for v in promo]
                  if promo is not None else 7),
            symbol=(["diamond" if bool(v) else "circle" for v in promo]
                    if promo is not None else "circle"),
        ),
        customdata=agregado["rotulo"],
        hovertemplate="%{x|%d/%m/%Y}<br>%{customdata}<extra></extra>")
    # Piso histórico: o menor preço já registrado para este café. É a resposta
    # visual a "compro agora?" — o mesmo dado da coluna "Acima do piso".
    piso = historico[coluna].min()
    if pd.notna(piso):
        figura.add_hline(y=piso, line_dash="dot", line_width=1, line_color="#a8a29e",
                         annotation_text=f"piso histórico · {dados.formatar_brl(piso)}",
                         annotation_position="bottom right", annotation_font_size=11,
                         annotation_font_color="#a8a29e")
    figura.update_xaxes(tickformat="%d/%m/%Y", hoverformat="%d/%m/%Y",
                        gridcolor="rgba(168, 162, 158, .10)")
    # preços de café não pedem centavos no eixo; zeroline ligada polui o fundo.
    # Série quase plana (dias sem mudança) precisa de centavos, senão os ticks
    # inteiros se repetem ("R$ 83, R$ 83") e o eixo vira ruído.
    intervalo = agregado[coluna].max() - agregado[coluna].min()
    figura.update_yaxes(tickprefix="R$ ",
                        tickformat=",.0f" if intervalo >= 2 else ",.2f",
                        gridcolor="rgba(168, 162, 158, .15)", zeroline=False)
    # altura explícita: o div padrão do to_html é height:100%, que estoura o
    # layout quando o htmx troca o fragmento fora de um contêiner dimensionado.
    # Fundo transparente e fonte igual ao painel — o tema é escuro fixo (base.html).
    figura.update_layout(margin=dict(t=10), height=420,
                         paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                         font_color="#e7e5e4", showlegend=False, dragmode=False,
                         hoverlabel=dict(bgcolor="#292524", bordercolor="#57534e",
                                         font_color="#e7e5e4"))
    # `js-plotly-plot` já no markup: o htmx reaplica class/style do HTML da
    # resposta (`attributesToSettle`) depois de rodar os scripts do swap. Sem a
    # classe no HTML, o settle apaga a que o Plotly acabou de adicionar e o CSS
    # deixa de posicionar as camadas SVG — piso e títulos de eixo caem abaixo do
    # painel (regressão vista no navegador em dez/2026).
    grafico = figura.to_html(
        full_html=False, include_plotlyjs=False, div_id="grafico-evolucao",
        config={"displayModeBar": False, "displaylogo": False, "responsive": True,
                "scrollZoom": False}).replace(
                    'class="plotly-graph-div"', 'class="plotly-graph-div js-plotly-plot"', 1)
    ctx["grafico"] = Markup(grafico)
    return ctx


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------

def _url_pagina(args) -> str:
    """URL canônica da página completa com os args correntes.

    O htmx 2 lê o header `HX-Push-Url` da resposta e atualiza a barra de
    endereço: filtros, ordenação e produto entram no histórico do navegador e
    sobrevivem ao F5 (o `index()` reparseia a query string e repopula o form).
    """
    # htmx envia todo o form, inclusive os vazios; a URL compartilhável só
    # carrega o que filtra
    par = {k: v for k, v in args.to_dict(flat=False).items() if any(x != "" for x in v)}
    return "/?" + urlencode(par, doseq=True) if par else "/"


@app.route("/")
def index():
    produtos, coletas, erro = _carregar()
    if erro:
        return render_template("aviso.html", mensagem=erro[0], detalhe=erro[1])
    if produtos.empty:
        return render_template("aviso.html",
                               mensagem="Banco ainda sem produtos. A primeira coleta da VPS preenche.",
                               detalhe="Coleta diária às 8h (horário de Brasília).")
    resumo = dados.resumo(produtos, coletas)
    ativos = produtos[produtos["ativo"]]
    filtrado = dados.filtrar(ativos, **_filtros(request.args))
    return render_template(
        "index.html",
        status=_status(coletas, resumo),
        kpis=_kpis(resumo),
        cards=_cards_visao(produtos),
        controles=_controles(ativos),
        filtros_atuais=_filtros(request.args),
        args=request.args,
        tabela=Markup(render_template("_tabela.html", **_contexto_tabela(filtrado, ativos, request.args))),
        evolucao=Markup(render_template("_evolucao.html",
                                        **_contexto_evolucao(filtrado, request.args))),
    )


@app.route("/tabela")
def tabela():
    """Fragmento da tabela filtrada/ordenada (e da evolução, via out-of-band)."""
    ativos, filtrado, erro = _filtrar_seguro(request.args)
    if erro:
        return Markup(f'<section id="tabela" class="painel"><p class="erro">{esc(erro)}</p></section>')
    corpo = render_template("_tabela.html", **_contexto_tabela(filtrado, ativos, request.args))
    evolucao = render_template("_evolucao.html",
                               **_contexto_evolucao(filtrado, request.args), oob=True)
    resposta = app.make_response(Markup(corpo) + Markup(evolucao))
    resposta.headers["HX-Push-Url"] = _url_pagina(request.args)
    return resposta


@app.route("/evolucao")
def evolucao():
    """Fragmento do gráfico de um produto, respeitando os filtros correntes."""
    _ativos, filtrado, erro = _filtrar_seguro(request.args)
    if erro:
        return Markup(f'<section id="evolucao" class="painel"><p class="erro">{esc(erro)}</p></section>')
    resposta = app.make_response(
        render_template("_evolucao.html", **_contexto_evolucao(filtrado, request.args)))
    resposta.headers["HX-Push-Url"] = _url_pagina(request.args)
    return resposta


@app.route("/health")
def health():
    return Response("ok", mimetype="text/plain")


@app.route("/static/plotly.min.js")
def plotly_js():
    resposta = Response(PLOTLY_JS, mimetype="application/javascript")
    resposta.headers["Cache-Control"] = "public, max-age=86400"
    return resposta


def main() -> None:
    from waitress import serve

    serve(app, host="127.0.0.1", port=8401, threads=4)


if __name__ == "__main__":
    main()
