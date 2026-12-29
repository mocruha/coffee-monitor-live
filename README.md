# Monitor de Cafés em Grãos — Casa Santa Luzia

**[Painel ao vivo → coffee-monitor.mogus.fyi](https://coffee-monitor.mogus.fyi/)** — público, sem login.

Monitoramento diário dos **cafés em grãos** vendidos no site do Casa Santa Luzia:
coleta da listagem em **SQLite** e geração de um **site estático (HTML/CSS/JS + Chart.js)**
servido diretamente pelo **Caddy** — **0 MB de RAM permanente** para o painel na VPS.

Especificação, modelo de dados e limites de requisição: [`AGENTS.md`](AGENTS.md) (§4–§7).

## Painel

- **Visão geral** (acima dos filtros, catálogo inteiro): KPIs no topo, 4 cards (maiores quedas, maiores altas na janela de 7 dias, mais perto do piso histórico e promoções ativas) e faixa de novidades dos últimos 3 dias.
- **Tabela instantânea**: filtros client-side por busca de nome (sem acento), peso (ordem numérica), torra, origem, marca (pesquisável e recolhível), preço, R$/kg e promoção; colunas de preço atual, referência (7 dias), variação (▲/▼ com cor), "acima do piso" e R$/kg, com `origem` e `torra` como metadado discreto sob o nome.
- **Evolução de preço (Chart.js local)**: série diária sob demanda (`historico/<id>.json`), agrupamento dia/semana/mês, métrica pacote ou R$/kg, linha tracejada do **piso histórico**, losangos nos dias em **promoção** e seletor com busca.
- **URL compartilhável**: filtros, ordenação e café selecionado sincronizados na query string.

## Arquitetura

Tudo na VPS pessoal, com um único timer diário (sem servidor web Python 24/7):

| Componente | Onde roda | Responsabilidade |
|---|---|---|
| Scraper + gerador | **VPS**, systemd user timer 1x/dia às 8h | Coleta `matinais/cafe/cafe-em-graos`, grava no SQLite e gera o build estático atômico em `SITE_DIR`. |
| Banco | **SQLite** (`~/.local/share/coffee-monitor/coffee.db`) | Fonte única de verdade: `produtos`, `precos`, `coletas`. |
| Site estático | `~/.local/share/coffee-monitor/site` | `index.html`, `style.css`, `app.js`, `chart.umd.min.js`, `catalogo.json`, `historico/<id>.json`, `health`. |
| Entrada | túnel **Cloudflare** → **Caddy** (`file_server`) | `coffee-monitor.mogus.fyi`; TLS na borda Cloudflare; zero daemon Python em execução. |

## Rodando localmente

**Setup** — Python 3.12+ e [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync --frozen
cp .env.example .env      # ajuste DATABASE_URL e CAFE_CONTATO
```

**Testes** — suíte offline em SQLite temporário por teste, contra as páginas reais de `tests/fixtures/`:

```bash
uv run --frozen pytest                                  # offline (padrão)
CAFE_LIVE=1 uv run --frozen pytest -k ao_vivo           # contra o site ao vivo
```

**Coleta e build estático:**

```bash
uv run --frozen python scripts/validar_parser.py                  # diagnóstico ao vivo, sem gravar
uv run --frozen python -m scrapers.santa_luzia --dry-run          # baixa e valida
uv run --frozen python -m scrapers.santa_luzia                    # coleta, grava e gera o site
uv run --frozen python -m dashboard.gerar --site-dir /tmp/site    # só regera o site a partir do banco
```

**Prévia local:**

```bash
python3 -m http.server 8401 --bind 127.0.0.1 --directory /tmp/site
```

## Configuração

| Chave | Onde é lida | Onde fica |
|---|---|---|
| `DATABASE_URL` | `os.environ` (`scrapers/base.py`) | `.env` local; na VPS, `~/.config/coffee-monitor/env` (0600) |
| `CAFE_CONTATO` | `os.environ` | idem; entra no `User-Agent` para identificação |
| `SITE_DIR` | `os.environ` (`scrapers/config.py`) | opcional; padrão `~/.local/share/coffee-monitor/site` |

`.env` está no `.gitignore`; só o `.env.example` vai para o Git.

## Estrutura

```text
scrapers/
  base.py           conexão com o banco (única fonte de DATABASE_URL; PRAGMAs SQLite)
  config.py         URL da listagem, SITE_DIR, limites de requisição
  fetch.py          cliente HTTPX + robots.txt + delay + backoff 429/5xx + teto
  extractors.py     parsing do cache Apollo __STATE__ (24 produtos/página)
  models.py         SQLAlchemy: produtos, precos, coletas
  persistencia.py   guarda de sanidade + upsert + auditoria
  santa_luzia.py    entry point: coleta, grava e regera o site estático
dashboard/
  dados.py          consultas de leitura (Python puro + SQLAlchemy, sem pandas)
  gerar.py          gerador atômico do site estático (JSONs + assets)
  static/           index.html, style.css, app.js, chart.umd.min.js, favicon.svg
scripts/
  validar_parser.py diagnóstico ao vivo, sem gravar
tests/              suíte offline; fixtures/ = 8 páginas reais (7 com produtos + vazia)
.github/workflows/
  testes.yml        uv lock --check + pytest (SQLite)
```

## Operação (VPS)

- **Coleta + build** às 8h (horário de Brasília) via `coffee-monitor-coleta.timer` (user systemd `oneshot`, sem sobreposição). Manual: `systemctl --user start coffee-monitor-coleta.service`; log: `journalctl --user -u coffee-monitor-coleta`.
- **Caddy** (trecho para servir o diretório estático):

  ```caddyfile
  coffee-monitor.mogus.fyi {
      root * /home/moc/.local/share/coffee-monitor/site
      encode gzip zstd
      file_server
      handle /health {
          respond "ok" 200
      }
  }
  ```

- **Guarda de sanidade**: aborta sem gravar e sem regerar o site se vierem menos de 5 produtos, queda acima de 50% vs. coleta anterior ou mais de 10% sem preço.
- **Códigos de saída** de `scrapers.santa_luzia`: `0` ok, `1` erro, `2` abortada pela guarda ou pela rede.
