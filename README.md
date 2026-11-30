# Monitor de Cafés em Grãos — Casa Santa Luzia

**[Painel ao vivo → coffee-monitor.mogus.fyi](https://coffee-monitor.mogus.fyi/)** — público, sem login.

Monitoramento dos **cafés em grãos** vendidos no site do Casa Santa Luzia:
coleta diária da listagem, histórico de preços em **SQLite** na VPS e painel
web **Flask + htmx** somente leitura.

Especificação, modelo de dados e limites de requisição: [`AGENTS.md`](AGENTS.md) (§4–§7).

## Painel

![Visão geral: KPIs no topo e cards de quedas, altas, piso, promoções, novidades e coleta](docs/img/dashboard-visao-geral.png)

![Tabela: filtros na lateral, variação com seta, acima do piso e R$/kg](docs/img/dashboard-tabela.png)

![Evolução: preço do pacote ao longo de 21 dias, com granularidade dia/semana/mês](docs/img/dashboard-evolucao.png)

> Capturas da versão Streamlit (layout antigo; o conteúdo é o mesmo portado ao
> painel Flask). Geradas offline a partir das páginas reais de
> `tests/fixtures/`; a série anterior ao último dia é sintética.

- **Visão geral** (home): KPIs do catálogo e seis cards — maiores quedas, maiores altas, **mais perto do piso histórico**, promoções ativas, novidades e situação da última coleta.
- **Tabela**: filtros por marca, peso, preço, R$/kg, promoção e busca por nome (htmx, sem recarregar a página); colunas de preço atual, preço anterior, variação (▲/▼ com cor), **"acima do piso"** e **R$/kg** — este último para comparar embalagens de 250 g com 1 kg sem se enganar.
- **Evolução de preço**: série de um produto por vez, com granularidade dia/semana/mês e métrica pacote/quilo.
- **Somente leitura**: o painel nunca escreve no banco; cada recarga relê o SQLite (sem cache).

## Arquitetura

Tudo na VPS pessoal; os componentes se comunicam **apenas pelo arquivo SQLite**:

| Componente | Onde roda | Responsabilidade |
|---|---|---|
| Scraper | **VPS**, systemd user timer 1x/dia às 20h | Coletar a listagem de `matinais/cafe/cafe-em-graos` e gravar no SQLite. |
| Banco | **SQLite** (`~/.local/share/coffee-monitor/coffee.db`, na VPS) | Única persistência: `produtos`, `precos`, `coletas`. |
| Painel | **VPS**, Flask/waitress em `127.0.0.1:8401` | Ler o SQLite e exibir. Somente leitura. |
| Entrada | túnel **Cloudflare** → Caddy (`127.0.0.1:8080`) | `coffee-monitor.mogus.fyi`; TLS na borda Cloudflare; nenhuma porta aberta na VPS. |

## Rodando localmente

**Setup** — Python 3.12+ e um `.venv`:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env      # ajuste DATABASE_URL (SQLite local) e CAFE_CONTATO
```

**Testes** — a suíte roda offline, em SQLite temporário por teste, contra o HTML real de `tests/fixtures/`:

```bash
.venv/bin/pytest                                                 # offline (padrão)
CAFE_LIVE=1 .venv/bin/pytest -k ao_vivo                          # contra o site ao vivo
```

**Coleta:**

```bash
.venv/bin/python scripts/validar_parser.py             # diagnóstico do parser
.venv/bin/python -m scrapers.santa_luzia --dry-run     # baixa e valida
.venv/bin/python -m scrapers.santa_luzia               # coleta e grava no banco do DATABASE_URL
```

**Painel** (abre em <http://127.0.0.1:8401>):

```bash
.venv/bin/python -m dashboard.app
```

**Migração Neon→SQLite** (rode uma vez; requer `psycopg`, que está em `requirements-dev.txt`):

```bash
DATABASE_URL=<url-do-neon> .venv/bin/python scripts/migrar_neon_sqlite.py \
    --destino sqlite:////caminho/coffee.db
```

## Configuração

| Chave | Onde é lida | Onde fica |
|---|---|---|
| `DATABASE_URL` | `os.environ` (`scrapers/base.py`) | `.env` local; na VPS, `~/.config/coffee-monitor/env` (0600, via `EnvironmentFile`) |
| `CAFE_CONTATO` | `os.environ` | idem; entra no `User-Agent` para identificação |

`.env` está no `.gitignore`; só o `.example` vai para o Git. Nenhuma credencial
é versionada.

## Estrutura

```
scrapers/
  base.py           conexão com o banco (única fonte de DATABASE_URL; PRAGMAs SQLite)
  config.py         URL da listagem, limites de requisição, marcas conhecidas
  fetch.py          cliente HTTPX + robots.txt + delay + backoff 429/5xx + teto
  extractors.py     parsing dos cards (título, preço, promoção, torra, processo, marca)
  models.py         SQLAlchemy: produtos, precos, coletas
  persistencia.py   guarda de sanidade + upsert + auditoria
  santa_luzia.py    entry point: coleta e grava
dashboard/
  app.py            painel Flask (rotas + fragmentos htmx)
  dados.py          consultas de leitura (variação via LAG em CTE)
  templates/        base/index/_tabela/_evolucao/aviso
  static/           htmx.min.js (plotly.js vem do pacote instalado, por rota)
scripts/
  validar_parser.py diagnóstico ao vivo, sem gravar
  migrar_neon_sqlite.py cópia única Neon→SQLite (idempotente por recusa)
tests/              suíte offline; fixtures/ = 8 páginas reais (7 com produtos + a vazia)
docs/               revisão do dashboard, plano de melhorias e pendências
.github/workflows/
  testes.yml        pytest (SQLite, sem service container)
```

## Operação (VPS)

- **Coleta diária** às 20h (horário de Brasília) via `coffee-monitor-coleta.timer`
  (user systemd). A unit `oneshot` não sobrepõe execuções. Manual:
  `systemctl --user start coffee-monitor-coleta.service`; log:
  `journalctl --user -u coffee-monitor-coleta`.
- **Painel**: `systemctl --user status coffee-monitor-web`; log:
  `journalctl --user -u coffee-monitor-web`. Health: `curl http://127.0.0.1:8401/health`.
- **Proxy/túnel**: Caddy roteia por Host header em `127.0.0.1:8080`; a entrada é o
  túnel `cloudflared` (`coffee-monitor.mogus.fyi → http://127.0.0.1:8080`).
  Nenhuma porta nova no firewall.
- **Guarda de sanidade**: antes de gravar, aborta sem snapshot se vierem menos de 5
  produtos, se houver queda acima de 50% em relação à coleta anterior ou se mais de 10%
  dos cards vierem sem preço — uma mudança de layout não envenena o histórico.
- **Códigos de saída** de `scrapers.santa_luzia`: `0` coleta ok, `1` erro (inclui
  `DATABASE_URL` ausente), `2` abortada pela guarda de sanidade ou pela rede.
