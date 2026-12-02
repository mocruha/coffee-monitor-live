# AGENTS.md — Monitor de Cafés em Grãos (Casa Santa Luzia)

> Contratos e decisões do projeto Santa Luzia. O que se deduz do repositório
> (estrutura, schema, comandos, stack) vive no código e no `README.md`; aqui
> fica apenas o que não se deduz. Seções citadas por comentários no código
> (§2, §4–§7, §11) mantêm a numeração.

## 1. Missão

Construir e manter um sistema de monitoramento de preços e modelos de **cafés em grãos** vendidos exclusivamente no site do **Casa Santa Luzia** (`santaluzia.com.br`). O sistema deve:

- Coletar dados **uma vez por dia** (20h, horário de Brasília).
- **Extrair tudo a partir da página de listagem** (cards de produto), sem acessar páginas de detalhes.
- Armazenar histórico de preços para calcular variações.
- Disponibilizar um **dashboard web** com filtros por peso, marca, preço, R$/kg e promoção.

---

## 2. Stack Tecnológica

Tudo roda numa única VPS, com os componentes acoplados **apenas pelo banco
SQLite** (§6). Dependências e versões: `requirements.txt` / `requirements-dev.txt`.

- Scraper: **Python 3.12**, **HTTPX**, **BeautifulSoup4 + lxml**, agendado por **systemd user timer na VPS** (20h), sem estado local além do banco.
- Persistência: **SQLite** (`~/.local/share/coffee-monitor/coffee.db`), **SQLAlchemy 2.x** sobre o `sqlite3` da stdlib. Concorrência por PRAGMA `journal_mode=WAL` + `busy_timeout` (`scrapers/base.py`). `DATABASE_URL` é segredo, nunca no código (§7.5).
- Dashboard: **Flask + waitress + htmx + Plotly** em `127.0.0.1:8401`, público, sem login, **somente leitura**, sem cache (cada request relê o banco). Entrada externa: túnel **Cloudflare** → **Caddy** em `127.0.0.1:8080` (TLS na borda; nenhuma porta aberta na VPS).
- Sem psycopg, sem Postgres no repo: a migração do histórico Neon→SQLite foi executada em 30/11/2026 e a fonte apagada (o script vive no Git, não mais no working tree). Sem Streamlit, sem Airflow, sem APScheduler, sem Playwright.
- Testes offline em SQLite (arquivo temporário por teste); o CI (`testes.yml`) roda a mesma suíte.

---

## 3. Arquitetura do Sistema

O scraper (timer) **escreve** no SQLite; o painel Flask **lê**. Nada mais
persiste. Os dois processos compartilham o arquivo — daí os PRAGMAs do §2.
Entrada externa: Cloudflare → túnel `cloudflared` → Caddy (roteia por Host
header) → painel. Diagrama e responsabilidades: `README.md` §Arquitetura.

- Exclusão mútua entre execuções: a unit `oneshot` não inicia uma segunda
  instância enquanto a anterior roda (§7.3) — não há lock em arquivo.
- Idempotência: URL única do produto (§4.3).

---

## 4. Estratégia de Extração (somente listagem)

### 4.1 Fontes de dados disponíveis no card

**Fonte A — título:** padrão `Café <nome> - <peso>g`. Regra de parsing (implementada em `scrapers/extractors.py::parse_titulo`):

1. Normalizar travessões e hífens tipográficos (`–`, `—`, `−`) para `-`.
2. Tomar o **último** token `<número><g|kg>` do título como peso (unidade obrigatória; números no nome não confundem).
3. Nome = tudo antes desse token, sem separador nas pontas. `g` → valor direto; `kg` → × 1000.

O regex ancorado original falhava em 38/51 títulos reais; a regressão está em `tests/test_extractors.py::test_regex_original_do_agents_md_falhava`.

**Fonte B — seletores do card (contrato de extração):**

- Preço atual: span `[class*="sellingPrice"]` — **único** preço; não existe preço de Pix na listagem.
- Preço original: span `[class*="listPrice"]`, só em promoção. `em_promocao = listPrice > sellingPrice`.
- URL: `a.clearLink` — chave única, absoluta, sem parâmetros de rastreio.
- Nome: span `[class*="productName"]`.
- Card: `[class*="galleryItem"]`; **página sem cards = fim da paginação**.

**Fonte C — cache Apollo embutido na listagem** (`data-varname="__STATE__"`, JSON):
traz `brand`, `Origem` e `Torra` de cada produto da **mesma** página que já
baixamos — nenhuma requisição a mais, nenhuma página de detalhe. É lido por
`extractors.extrair_metadados` e casado por caminho do produto. Cobertura ao vivo
(02/12/2026, 50 produtos): marca 50/50, origem 49/50, torra 24/50.

Armadilhas do HTML VTEX:

1. O span `productBrand` contém o **nome do produto**, não a marca — a marca é o `brand` do cache Apollo (`extractors.extrair_metadados`); a lista manual `MARCAS_CONHECIDAS` foi aposentada.
2. O preço vem fatiado em spans e o texto sai espaçado (`R$ 82 , 00`): remover todos os espaços antes de casar o número, senão vira `None` silenciosamente.
3. Os ids do cache vêm com `$` prefixado ao vivo e sem `$` nas capturas antigas: `extractors._resolver` testa as duas formas.

### 4.2 Atributos "difíceis" (torra, processo)

Sem página de detalhes: **torra** vem da especificação do catálogo (25/51
produtos) com **fallback no título** (4/51, `TORRA_RE` em
`scrapers/extractors.py`); **processo** continua só do título (`PROCESSO_RE`),
1/51 — a listagem não tem campo de processo de produção e o texto livre fala em
"dulçor natural", não em método colhido. **Classificação (especial/gourmet)**
também não existe como campo: só título de marketing (7/51 "Especial", 4/51
"Gourmet") e clusters promocionais — sem coluna, para não deixar a tabela
cheia de vazio. Sem LLM nem enriquecimento automático. Regressões:
`tests/test_extractors.py::test_metadados_do_catalogo_cobrem_quase_tudo`,
`test_titulo_sigue_informando_torra_e_processo`.

### 4.3 Identificação única do produto

A URL do produto é a chave única (`produtos.url UNIQUE`): estável entre execuções, evita duplicatas mesmo se o título mudar. Idempotência garantida pelo banco.

---

## 5. Política de Limitação de Requisições

Os números vivem em `scrapers/config.py`; esta tabela é o contrato que eles implementam.

| Parâmetro | Valor | Descrição |
|---|---|---|
| `DOWNLOAD_DELAY` | 2 segundos | Intervalo mínimo entre requisições consecutivas |
| `CONCURRENT_REQUESTS_PER_DOMAIN` | 2 | Máximo de 2 requisições simultâneas ao mesmo domínio |
| `MAX_REQUESTS_PER_SCRAPE` | 20 | Teto absoluto por execução |
| `ROBOTS_TXT_OBEY` | True | Respeitar robots.txt; se houver Crawl-delay, usar o maior |
| `USER_AGENT` | `Mozilla/5.0 (compatible; SantaLuziaCafeTracker/2.0; <contato>)` | Contato de `CAFE_CONTATO`, sanitizado para ASCII (acento em cabeçalho HTTP estoura `UnicodeEncodeError`) |
| `TIMEOUT` | 15s | Timeout por requisição |

Erros (constantes em `config.py`, lógica em `scrapers/fetch.py`): **429** → `Retry-After` ou backoff 10s → 20s → 40s, aborta após 2 tentativas; **5xx/timeout** → espera 5s, 1 retry, aborta se persistir.

Não sobreposição de execuções: `concurrency` do workflow (§7.3).

---

## 6. Modelo de Dados (SQLite)

Banco: `~/.local/share/coffee-monitor/coffee.db` na VPS. Schema autoritativo:
`scrapers/models.py` (SQLAlchemy), criado de forma idempotente por
`models.criar_schema` na primeira execução. Tabelas: `produtos`, `precos`,
`coletas` (auditoria de cada execução).

- Datas gravadas em **UTC** (no SQLite chegam como texto naive-UTC;
  `pd.to_datetime(..., utc=True)` as lê de volta como UTC — não converter na
  gravação nem na migração). Conversão para `America/Sao_Paulo` **apenas na
  exibição** do dashboard.
- `preco_por_kg` **não é coluna**: calcula-se `preco / peso_g * 1000` no dashboard.
- **Variação (janela de 7 dias):** preço atual contra a **última coleta com pelo menos 7 dias** (CTEs `corte`/`referencia`), calculada sobre o histórico completo e só então filtrada para o snapshot mais recente — filtrar antes deixaria a coluna inteira `NULL`, sem erro. Café com menos de 7 dias de histórico compara com a **primeira aparição** (`referencia_e_primeira`); com uma coleta só, a variação é `NULL`. Padrão: `dashboard/dados.py::CONSULTA_ATUAL`; regressões: `test_variacao_usa_janela_de_sete_dias`, `test_variacao_fallback_para_a_primeira_aparicao`, `test_carregar_produtos_traz_variacao`.

---

## 7. Estrutura, Fluxo de Trabalho e Segurança

### 7.1 Estrutura de diretórios

```text
coffee-monitor-live/
├── .github/
│   └── workflows/
│       └── testes.yml            # pytest em SQLite (sem service container)
├── scrapers/
│   ├── __init__.py
│   ├── base.py                   # conexão com o banco (única fonte de DATABASE_URL; PRAGMAs SQLite)
│   ├── config.py                 # alvo, limites do §5
│   ├── fetch.py                  # cliente HTTPX + robots.txt + delay + backoff
│   ├── extractors.py             # parsing da listagem (§4: cards + cache Apollo)
│   ├── models.py                 # SQLAlchemy: produtos, precos, coletas
│   ├── persistencia.py           # guarda de sanidade + upsert + auditoria
│   └── santa_luzia.py            # entry point: coleta e grava  (python -m scrapers.santa_luzia)
├── dashboard/
│   ├── __init__.py
│   ├── app.py                    # entry point do painel Flask (python -m dashboard.app)
│   ├── dados.py                  # consultas de leitura
│   ├── templates/                # base, index, _tabela, _evolucao, aviso
│   └── static/                   # htmx.min.js (plotly.js vem do pacote, por rota)
├── scripts/
│   └── validar_parser.py         # diagnóstico ao vivo, sem gravar
├── tests/
│   ├── conftest.py               # engine SQLite temporário por teste
│   ├── test_extractors.py        # parsing e regressão de layout
│   ├── test_persistencia.py      # gravação, guarda de sanidade, auditoria
│   ├── test_dashboard_dados.py   # variação (janela de 7 dias), somente leitura, resumo
│   ├── test_dashboard_app.py     # painel Flask via test_client()
│   ├── test_santa_luzia.py       # integração offline do entry point
│   └── fixtures/                 # 8 páginas reais + snapshot dos 51 produtos
├── docs/                         # revisão do dashboard, plano de melhorias, imagens
├── .env.example
├── .gitignore
├── requirements.txt              # runtime (scraper + painel)
├── requirements-dev.txt          # pytest
├── pytest.ini
├── README.md
└── AGENTS.md
```

### 7.2 Desenvolvimento do Scraper

- Parsing: `scrapers/extractors.py` (funções e normalizações documentadas no próprio módulo). Lista vazia de `extrair_cards` é o critério de parada da paginação.
- Persistência (`scrapers/persistencia.py`): produto novo é inserido; existente é atualizado (`ultima_visao`, `ativo=TRUE`); produto ausente da coleta vira `ativo=FALSE` e sai da tabela principal, **mantendo o histórico**. `precos` recebe **uma linha por produto por execução**, sempre.
- **Guarda de sanidade**: aborta **sem snapshot** se a coleta vier abaixo de `GUARDA_MIN_PRODUTOS`, com queda acima de `GUARDA_QUEDA_MAX` vs. coleta anterior, ou acima de `GUARDA_MAX_SEM_PRECO` de cards sem preço (valores em `config.py`). Impede mudança de layout de envenenar o histórico.

### 7.3 Agendamento — systemd user timer (VPS)

Coleta **1x/dia às 20h** de Brasília: `coffee-monitor-coleta.timer`
(`OnCalendar=*-*-* 20:00:00 America/Sao_Paulo`, `Persistent=true`) dispara
`coffee-monitor-coleta.service` (`Type=oneshot`,
`python -m scrapers.santa_luzia`). Disparo manual:
`systemctl --user start coffee-monitor-coleta.service`.

- **Não sobreposição:** a unit `oneshot` não inicia uma segunda instância
  enquanto a anterior roda — substitui o `concurrency` do workflow antigo.
- **Segredos:** `EnvironmentFile=%h/.config/coffee-monitor/env` (0600) nas
  units de coleta e painel (`DATABASE_URL`, `CAFE_CONTATO`).
- Log: `journalctl --user -u coffee-monitor-coleta`.

### 7.4 Dashboard

- **Somente leitura** por política; `tests/test_dashboard_dados.py::test_dashboard_nao_escreve` varre `dashboard/dados.py` por comandos de escrita.
- **Sem cache de consulta**: cada request relê o SQLite (local, ~34 ms medidos). Os filtros vivem na query string; `/tabela` e `/evolucao` são fragmentos htmx endereçáveis, e a página completa funciona sem JavaScript.
- KPIs e cards da home olham o **catálogo inteiro**; os filtros laterais atingem **apenas Tabela e Evolução**.
- "Novidade" = **primeira aparição** (`MIN(precos.data_coleta)`), nunca `produtos.criado_em` (numa migração todos nascem no mesmo dia).
- Produto **sem peso continua visível** (R$/kg em branco): valor desconhecido nunca é "fora da faixa". `dados.formatar_peso` é o único formatador de peso (evita `nang`).
- Evolução: **um produto por vez**, rótulo único via `dados.opcoes_produto` (há homônimos), histórico pelo `produto_id`, **última coleta de cada dia** (`dados.ultima_por_dia`), agregação pela média (`dados.agregar_periodo`). O seletor **pré-seleciona o café de maior |variação|** (a seção não nasce vazia) e o gráfico marca o **piso histórico** e os **dias em promoção**.
- Layout, filtros e colunas: `README.md` §Painel e `dashboard/app.py`.

### 7.5 Regras de Segurança (obrigatórias)

1. **NUNCA** escrever strings de conexão, tokens ou senhas diretamente no código. Sempre ler de variáveis de ambiente.
2. Em Python, `DATABASE_URL` vem de `os.environ`, centralizada em `scrapers/base.py` — scraper e painel passam por `base.criar_engine`; não existe mais `st.secrets`.
3. Na VPS, as credenciais ficam em `~/.config/coffee-monitor/env` (0600, fora do repo), injetadas por `EnvironmentFile` nas units systemd. Nunca em `argv`.
4. O único workflow restante (`testes.yml`) não usa segredo; os secrets de Actions (Neon, contato) foram aposentados com o fim da coleta lá e o apagamento do Neon.
5. Nunca commitar `.env`, `.db`, `.sqlite` ou qualquer arquivo com credenciais.

---

## 8. Comandos

Testes, coleta, diagnóstico e dashboard: `README.md` (§Rodando localmente, §Operação).

---

## 9. Considerações e Riscos

- **Mudanças de layout:** seletores CSS podem quebrar. Ao notar falha, rodar `.venv/bin/pytest` (regressão contra HTML real) e `.venv/bin/python scripts/validar_parser.py`.
- **Como testar se o painel responde:** `curl http://127.0.0.1:8401/health` → `ok` (loopback, direto no waitress); público: `curl -s https://coffee-monitor.mogus.fyi/health` → `ok` (túnel + Caddy). O Caddy responde `404` sem o Host header correto — é o roteamento por hostname, não falha.
- **Como testar a coleta:** última linha de `coletas` (`status`, `itens_gravados`) e `journalctl --user -u coffee-monitor-coleta`.
- **Concorrência SQLite:** painel (leituras) e timer (escrita) no mesmo arquivo só é seguro com WAL + `busy_timeout` — os PRAGMAs vivem em `scrapers/base.py::criar_engine`; não removê-los.

---

## 10. Estado do projeto

Concluído:

- [x] Arquitetura de coleta + painel com o modelo de dados da §6 — desde
      novembro/2026 tudo numa única VPS com SQLite (antes: Actions + Neon + Streamlit).
- [x] Scraper completo: `scrapers/{base,config,fetch,extractors,models,persistencia,santa_luzia}.py`.
- [x] Suíte de testes offline (SQLite por teste) + 1 teste de rede opt-in; o CI roda a mesma suíte.
- [x] Painel web **Flask + htmx + Plotly** publicado em
      `https://coffee-monitor.mogus.fyi/` (túnel Cloudflare → Caddy → waitress `127.0.0.1:8401`).
- [x] Migração do histórico Neon→SQLite (executada em 30/11/2026: 92 produtos, 2.714 preços, 54 coletas).
- [x] Coleta diária como `coffee-monitor-coleta.timer` (20h America/Sao_Paulo) na VPS.
- [x] Streamlit Community Cloud desativado e Neon apagado (30/11/2026) — sem rollback externo; a rede de segurança passa a ser o próprio arquivo na VPS (sem backup, decisão vigente do dono).

Em aberto:

- [ ] Acompanhar as primeiras execuções do timer (`journalctl --user -u coffee-monitor-coleta`)
      e a tabela `coletas` para confirmar a estabilidade da coleta diária na VPS.
- [ ] Triar os itens de melhoria em `docs/plano-melhorias-dashboard-outubro-2026.md`.

---

## 11. Fatos verificados na fonte (13/10/2026)

Recon ao vivo; o essencial também está no docstring de `scrapers/config.py`. Continua válido — a extração não mudou.

- Alvo: categoria `matinais/cafe/cafe-em-graos` (ID 25619), exclusiva de grãos — URL e ID em `config.py` (`LISTAGEM_URL`, `CATEGORIA_ID`). `robots.txt` libera a categoria e as páginas de produto.
- **Não existe atalho JSON:** a API legada (`/api/catalog_system/pub/products/search`) responde HTTP 200 com lista vazia. A extração é por HTML.
- Paginação: 8 itens por página; da página vazia em diante o site responde **HTTP 200 normal, sem cards** — o critério de parada é "página sem cards", não erro.
- Seletores do card: §4.1. Números do dia (51 produtos, faixas de preço): fixtures em `tests/fixtures/`.

## 12. Git

- Branch `<agente>/<tipo>/<resumo>` (`opencode/feat/...`; `omp` foi aposentado), derivada da `main`.
- PR via `gh` para a `main`, sem merge; agente nunca faz force-push nem push direto na `main`.
