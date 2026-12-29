# AGENTS.md — Monitor de Cafés em Grãos (Casa Santa Luzia)

> Contratos e decisões do projeto Santa Luzia. O que se deduz do repositório
> (estrutura, schema, comandos, stack) vive no código e no `README.md`; aqui
> fica apenas o que não se deduz. Seções citadas por comentários no código
> (§2, §4–§7, §11) mantêm a numeração.

## 1. Missão

Construir e manter um sistema de monitoramento de preços e modelos de **cafés em grãos** vendidos exclusivamente no site do **Casa Santa Luzia** (`santaluzia.com.br`). O sistema deve:

- Coletar dados **uma vez por dia** (8h, horário de Brasília).
- **Extrair tudo a partir da página de listagem** (cards de produto), sem acessar páginas de detalhes.
- Armazenar histórico de preços para calcular variações.
- Disponibilizar um **dashboard web** com filtros por peso, marca, preço, R$/kg e promoção.

---

## 2. Stack Tecnológica

Tudo numa única VPS, com o banco SQLite como fonte de verdade e o painel
publicado como **site estático** pelo Caddy (§3). Dependências e versões:
`pyproject.toml` / `uv.lock` (gerenciados por `uv`).

- Scraper e gerador: **Python 3.12**, **HTTPX** e **SQLAlchemy 2.x** (sobre o `sqlite3` da stdlib), agendados por **systemd user timer na VPS** (8h). Sem `pandas`, `plotly`, `flask`, `waitress`, `beautifulsoup4` ou `lxml`.
- Persistência: **SQLite** (`~/.local/share/coffee-monitor/coffee.db`). PRAGMAs `journal_mode=WAL` + `busy_timeout` (`scrapers/base.py`). `DATABASE_URL` é segredo, nunca no código (§7.5).
- Painel: **HTML/CSS/JS estático + Chart.js 4.x local** gerado em `~/.local/share/coffee-monitor/site` (`SITE_DIR`) ao fim de cada coleta ok (ou via `python -m dashboard.gerar`) e servido pelo **Caddy** (`file_server`). Entrada externa: túnel **Cloudflare** → **Caddy** (TLS na borda; nenhuma porta aberta na VPS; 0 MB de RAM Python em runtime).
- Sem psycopg, sem Postgres, sem Streamlit, sem Airflow, sem APScheduler, sem Playwright, sem build Node/npm.
- Testes offline em SQLite (arquivo temporário por teste); o CI (`testes.yml`) roda `uv lock --check` e a mesma suíte.

---

## 3. Arquitetura do Sistema

O scraper (timer) **escreve** no SQLite e, se a coleta passar na guarda de
sanidade, gera de forma atômica o site estático em `SITE_DIR` (staging +
rename, permissões `0755`/`0644`). O Caddy serve direto do disco — nenhum
processo Python fica residente na memória. Diagrama e Caddyfile: `README.md`.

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

**Fonte B — cache Apollo embutido na listagem** (`data-varname="__STATE__"`, JSON):
a VTEX IO server-rendered traz **24 produtos por página** em
`ROOT_QUERY.productSearch`, mas o HTML SSR renderiza apenas os **8 primeiros**
cards `[class*="galleryItem"]` (o React hidrata os outros 16 no navegador).
Por isso `extractors.extrair_cards` lê direto do `__STATE__` (nenhuma
requisição a mais, nenhuma página de detalhe), cobrindo:

- Nome/título: `productName`.
- URL: `link` (canonizada para absoluta, sem parâmetros de rastreio).
- Preço atual e original: `commertialOffer.Price` e `commertialOffer.ListPrice`
  (único preço; não existe preço de Pix na listagem). `em_promocao = ListPrice > Price`.
- Disponibilidade: produtos com todas as ofertas em `AvailableQuantity <= 0`
  são ignorados (a VTEX mantém preço antigo no cache para esgotados).
- Metadados: `brand`, `Origem` e `Torra` (`specificationGroups`).
- Página sem produtos (`products: []` em `ROOT_QUERY.productSearch`) = fim da paginação.

Armadilhas do HTML/cache VTEX:

1. O SSR entrega só 8 cards `[class*="galleryItem"]` por página — iterar no DOM descarta 2/3 do catálogo.
2. O span `productBrand` do DOM contém o **nome do produto**, não a marca — a marca é o `brand` do cache Apollo.
3. Os ids do cache vêm com `$` prefixado ao vivo e sem `$` nas capturas antigas: `extractors._resolver` testa as duas formas.
4. A chave `items` do produto no `__STATE__` vem parametrizada (`items({"filter":"ALL_AVAILABLE"})`): casar por prefixo `items(`.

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

Ver `README.md` e a árvore do repositório (`scrapers/`, `dashboard/`, `scripts/`, `tests/`).

### 7.2 Desenvolvimento do Scraper

- Parsing: `scrapers/extractors.py` (funções e normalizações documentadas no próprio módulo). Lista vazia de `extrair_cards` é o critério de parada da paginação.
- Persistência (`scrapers/persistencia.py`): produto novo é inserido; existente é atualizado (`ultima_visao`, `ativo=TRUE`); produto ausente da coleta vira `ativo=FALSE` e sai da tabela principal, **mantendo o histórico**. `precos` recebe **uma linha por produto por execução**, sempre.
- **Guarda de sanidade**: aborta **sem snapshot** se a coleta vier abaixo de `GUARDA_MIN_PRODUTOS`, com queda acima de `GUARDA_QUEDA_MAX` vs. coleta anterior, ou acima de `GUARDA_MAX_SEM_PRECO` de cards sem preço (valores em `config.py`). Impede mudança de layout de envenenar o histórico.

### 7.3 Agendamento — systemd user timer (VPS)

Coleta **1x/dia às 8h** de Brasília: `coffee-monitor-coleta.timer`
(`OnCalendar=*-*-* 08:00:00 America/Sao_Paulo`, `Persistent=true`) dispara
`coffee-monitor-coleta.service` (`Type=oneshot`,
`python -m scrapers.santa_luzia`). Disparo manual:
`systemctl --user start coffee-monitor-coleta.service`.

- **Não sobreposição:** a unit `oneshot` não inicia uma segunda instância
  enquanto a anterior roda — substitui o `concurrency` do workflow antigo.
- **Segredos:** `EnvironmentFile=%h/.config/coffee-monitor/env` (0600) na
  unit de coleta (`DATABASE_URL`, `CAFE_CONTATO`, opcional `SITE_DIR`).
- Não existe mais serviço web Python (`coffee-monitor-web.service`): o Caddy serve `SITE_DIR` diretamente.
- Log: `journalctl --user -u coffee-monitor-coleta`.

### 7.4 Dashboard (site estático)

- **Somente leitura** por política; `tests/test_dashboard_dados.py::test_dashboard_nao_escreve` varre `dashboard/dados.py` por comandos de escrita.
- **Publicação atômica**: `dashboard/gerar.py` gera `catalogo.json`, `historico/<id>.json`, `health` e assets com hash de cache-busting em diretório staging (`0755`/`0644`) e troca por rename.
- KPIs e cards da **Visão geral** ficam acima dos filtros e olham o **catálogo inteiro**; os filtros laterais atingem **apenas Tabela e Evolução**.
- "Novidade" = **primeira aparição** (`MIN(precos.data_coleta)`), nunca `produtos.criado_em`.
- Produto **sem peso continua visível** (R$/kg em branco): valor desconhecido nunca é "fora da faixa". `dados.formatar_peso` é o único formatador de peso.
- Evolução (Chart.js local): **um produto por vez**, rótulo único via `dados.opcoes_produto` (há homônimos), histórico diário carregado sob demanda de `historico/<id>.json`, última coleta de cada dia BRT (`dados.ultima_por_dia`), pré-seleciona o café de maior |variação|, marca **piso histórico** e **dias em promoção**.
- Filtros e URL compartilhável: `dashboard/static/app.js` sincroniza tudo via `URLSearchParams` + `history.replaceState`.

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
- **Como testar se o painel responde:** `curl -s https://coffee-monitor.mogus.fyi/health` → `ok` (Caddy `file_server`) e conferir `catalogo.json` / `index.html` em `SITE_DIR`.
- **Como testar a coleta:** última linha de `coletas` (`status`, `itens_gravados`) e `journalctl --user -u coffee-monitor-coleta`.
- **Concorrência SQLite:** apenas o timer abre o arquivo em escrita; WAL + `busy_timeout` permanecem em `scrapers/base.py::criar_engine` para segurança em execuções manuais simultâneas ao `dashboard.gerar`.

---

## 10. Estado do projeto

Em migração para **site estático + Chart.js servido pelo Caddy** (reestruturação da VPS, dez/2026): zero daemon Python em execução, 2 dependências de runtime (`httpx`, `SQLAlchemy`) e build atômico após cada coleta diária às 8h BRT. Neon e Streamlit foram desativados em 30/11/2026 (o arquivo SQLite na VPS é a única cópia, decisão vigente do dono).

Em aberto:

- [ ] Validar a primeira execução do timer e o `file_server` do Caddy na VPS nova após o merge.

---

## 11. Fatos verificados na fonte (13/10/2026, revisado em 28/12/2026)

Recon ao vivo; o essencial também está no docstring de `scrapers/config.py`.

- Alvo: categoria `matinais/cafe/cafe-em-graos` (ID 25619), exclusiva de grãos — URL em `config.py` (`LISTAGEM_URL`). `robots.txt` libera a categoria e as páginas de produto.
- **Não existe atalho JSON:** a API legada (`/api/catalog_system/pub/products/search`) e a Intelligent Search REST (`/api/io/_v/api/intelligent-search/product_search/...`) respondem HTTP 200 com lista vazia. A extração é pelo HTML inicial, lendo o JSON `__STATE__` (`ROOT_QUERY.productSearch`).
- Paginação: **24 itens por página no `__STATE__`** (o SSR só renderiza 8 cards `[class*="galleryItem"]` no DOM); da página vazia em diante o site responde **HTTP 200 normal com `products: []`** — o critério de parada é lista vazia, não erro.
- Contrato de extração: §4.1. Números das fixtures de 13/10/2026 (147 produtos no `__STATE__`, 51 nos cards SSR): `tests/fixtures/`. Em 28/12/2026 ao vivo: 133 no `__STATE__` (132 disponíveis, 1 esgotado).

## 12. Git

- Branch derivada da `main` usando o prefixo do harness ativo (`pi/`, `oc/` ou `agy/`).
- PR para a `main` sem merge; agente nunca faz force-push nem push direto na `main`.
