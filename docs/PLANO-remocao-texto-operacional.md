# Plano — remoção do texto operacional do painel público

> **Estado:** apenas plano. Nada foi removido neste PR. A execução vem num PR
> separado, com escopo em `dashboard/templates/`, `dashboard/app.py` (mensagens de
> erro) e `tests/test_dashboard_app.py`. `scrapers/`, banco, timers e units não
> entram.
>
> **Alvo:** `https://coffee-monitor.mogus.fyi/` — público, sem login. Texto sobre
> script, arquitetura interna e comandos de terminal pertence ao `README.md`
> (§Rodando localmente, §Operação) e ao `AGENTS.md` (§2, §7.3, §9), não à UI.
>
> **Baseline medido (01/12/2026):** `.venv/bin/pytest` → `101 passed, 1 skipped`
> (mesma suíte que o `.github/workflows/testes.yml` roda com `pytest`).

---

## 1. Estado atual — inventário do que foi achado

Método: leitura de `dashboard/templates/*.html`, `dashboard/app.py` e
`dashboard/static/`; renderização das rotas com o snapshot real de
`tests/fixtures/` (51 produtos, 2 coletas) e contagem dos termos proibidos no
HTML **final** (não só no fonte).

### 1.1 Rodapé de todas as páginas — o bloco principal

`dashboard/templates/base.html:162-165`:

```html
<footer class="rodape">
  <p class="caption">Dados coletados 1×/dia às 20h (Brasília) a partir da listagem pública do Casa Santa Luzia. O painel relê o banco a cada recarga; não há cache.</p>
  <p class="caption">Falha na coleta? <code>journalctl --user -u coffee-monitor-coleta</code> na VPS.</p>
</footer>
```

| # | Trecho | O que diz | Visibilidade |
|---|---|---|---|
| 1 | `base.html:163` — "Dados coletados 1×/dia às 20h (Brasília) a partir da listagem pública…" | frequência + origem da coleta (infra) | **todas** as páginas completas: `/` (`index.html`) e a página de erro (`aviso.html`), ambas via `{% extends "base.html" %}` |
| 2 | `base.html:163` — "O painel relê o banco a cada recarga; não há cache." | arquitetura interna (SQLite, ausência de cache) | idem |
| 3 | `base.html:164` — "Falha na coleta? `journalctl --user -u coffee-monitor-coleta` na VPS." | comando de terminal + nome de unit systemd | idem |

Os fragmentos `/tabela` e `/evolucao` **não** herdam `base.html` (são renderizados
por `render_template("_tabela.html"…)` / `("_evolucao.html"…)` e trocados via
htmx), então o rodapé não aparece neles isoladamente — mas aparece em toda página
completa, inclusive na de erro.

**Nenhum teste depende desse texto.** `grep -rn` por `rodape`, `journalctl`,
`Dados coletados`, `Falha na coleta` em `tests/` não retorna nada; as asserções de
`tests/test_dashboard_app.py` miram seções (`#tabela`, `#evolucao`, KPIs, `#health`).

### 1.2 CSS órfão do mesmo bloco

`dashboard/templates/base.html:138-139`:

```css
.rodape { margin-top: 2rem; padding-top: 1rem; border-top: 1px solid #362f2b; }
.rodape code { font-size: .78rem; color: #d6d3d1; }
```

`.rodape` só é usada pelo `<footer>` acima (`base.html:162`). `.caption` **continua
em uso** em: `index.html:31,37,73,91,92`; `aviso.html:9`; `_tabela.html:50,56`;
`_evolucao.html:3,19,28,40,47` — não remover. Depois da remoção não sobra nenhum
`<code>` no app (grep: o único `code` do projeto é `base.html:164`), então
`.rodape code` não tem consumidor.

### 1.3 Barra de status da home — "VPS" vazando para o usuário

`dashboard/templates/index.html:8-14`:

- `:9` "Nenhuma coleta registrada ainda. **A coleta roda na VPS**, 1x/dia às 20h (horário de Brasília)."
- `:11` "Última coleta: … (horário de Brasília) — status **ok**. **Coleta diária às 20h (VPS).**"
- `:13` idem, no ramo de erro, também com "Coleta diária às 20h (VPS)."

Aqui o dado útil (quando foi a última coleta, status, mensagem) é legítimo; a
menção "na VPS"/"(VPS)" é detalhe de implantação. Visível só em `/`.

### 1.4 Página de erro (`aviso.html`) — mistura erro com instrução de operação

`dashboard/templates/aviso.html:7-10`:

```html
<div class="painel">
  <p class="erro">{{ mensagem }}</p>
  {% if detalhe %}<p class="caption">{{ detalhe }}</p>{% endif %}
</div>
```

O template é genérico; o vazamento está nas strings que `dashboard/app.py` injeta:

| # | Origem | Texto mostrado |
|---|---|---|
| 4 | `app.py:127-129` (`ConfiguracaoAusente`) | `mensagem` = `str(erro)` de `scrapers/base.py:31-35` → "**DATABASE_URL** não definida. **Na VPS**, ela vem de `~/.config/coffee-monitor/env` (**EnvironmentFile** das units); localmente, exporte a variável ou use um arquivo `.env`." **e** `detalhe` = "Na VPS, DATABASE_URL vem de `~/.config/coffee-monitor/env`; localmente, exporte a variável ou use `.env`." |
| 5 | `app.py:496-498` (banco sem produtos) | `mensagem` = "Banco ainda sem produtos. **A primeira coleta da VPS preenche.**" / `detalhe` = "Coleta diária às 20h (horário de Brasília)." |
| 6 | `app.py:130-131` (qualquer outra exceção) | "Não consegui ler o banco: `no such table: precos`" — nome de tabela/schema na tela (não é comando, mas é interno) |

O item 4 é o mais grave: **se `DATABASE_URL` faltar em produção, a home pública
exibe o caminho do arquivo de segredos e a instrução de configuração**. Provado
renderizando a rota sem a variável (trecho real):

```html
<div class="painel">
  <p class="erro">DATABASE_URL não definida. Na VPS, ela vem de ~/.config/coffee-monitor/env (EnvironmentFile das units); localmente, exporte a variável ou use um arquivo .env.</p>
  <p class="caption">Na VPS, DATABASE_URL vem de ~/.config/coffee-monitor/env; localmente, exporte a variável ou use .env.</p>
</div>
```

O `aviso.html` também é o que a rota `/` usa quando o banco está vazio
(`app.py:495-498`), então "aviso" hoje significa três coisas diferentes: erro de
configuração, banco vazio e erro de driver.

### 1.5 Contagem de termos no HTML renderizado (antes)

```
/                     -> journalctl: 1, VPS: 2, banco: 1, cache: 1
/tabela               -> (nenhum)
/evolucao             -> (nenhum)
/health               -> (nenhum)
/ sem DATABASE_URL    -> journalctl: 1, DATABASE_URL: 2, VPS: 3, banco: 1,
                         cache: 1, EnvironmentFile: 1
/ com banco vazio     -> journalctl: 1, VPS: 2, banco: 1, cache: 1
/ com banco sem schema-> journalctl: 1, VPS: 1, banco: 2, cache: 1
```

`dashboard/static/` **não tem texto operacional**: `favicon.svg` (só paths SVG,
262 B) e `htmx.min.js` (biblioteca, 52 KB). Não há folha de estilo externa — todo
o CSS vive no `<style>` de `base.html`.

### 1.6 Falsos positivos (não remover)

| Onde | Texto | Por quê fica |
|---|---|---|
| `index.html:33` | placeholder "ex.: orfeu, zaro, nanolote" | ajuda de busca, é dado do domínio |
| `index.html:73` | "Produtos sem peso cadastrado continuam na lista (R$/kg não calculável)." | regra de comportamento visível ao usuário |
| `index.html:91` | "veja a seção **Tabela**" | navegação, não operação |
| `_tabela.html:50` | "Preços da coleta de … (horário de Brasília)." | frescor do dado; teste `test_tabela_tem_link_da_loja_e_sem_coluna_coleta` depende de "Preços da coleta de " |
| `_tabela.html:56` | "N produto(s) comparam com uma coleta de mais de um dia atrás…" | explica a semântica da variação |
| `_evolucao.html:3` | "Usa a **última coleta de cada dia** (no histórico antigo, a das 20h)…" | semântica do gráfico; a menção ao "histórico antigo" é jargão interno — reescrever é opcional (P3), o texto é necessário |
| `_evolucao.html:47` | "Cafés com menos de duas coletas em dias distintos não aparecem na seleção." | regra do seletor; teste `test_evolucao_esconde_cafe_sem_historico` depende de "não aparecem na seleção" |
| `dashboard/app.py:1-16`, `dashboard/dados.py:1-13` | docstrings com `python -m …`, `DATABASE_URL` | não são renderizadas — documentação de módulo, mantém |

---

## 2. O que fica no app vs. o que migra para README/`docs/`

Princípio: a UI responde **"qual o preço e quão fresco é o dado"**. Operação
(como rodar, como diagnosticar) fica no repositório.

| Informação removida da UI | Já existe em | Ação |
|---|---|---|
| coleta 1×/dia às 20h (Brasília), origem na listagem | `README.md:30` (§Arquitetura), `README.md:101` (§Operação), `AGENTS.md` §1/§7.3 | nada a migrar; só remover |
| "relê o banco a cada recarga; não há cache" | `README.md:22` ("cada recarga relê o SQLite (sem cache)"), `AGENTS.md` §2 e §7.4 | nada a migrar |
| `journalctl --user -u coffee-monitor-coleta` | `README.md:106` (§Operação), `AGENTS.md` §7.3 e §9 (diagnóstico) | nada a migrar |
| `~/.config/coffee-monitor/env` / `EnvironmentFile` / `DATABASE_URL` | `README.md:70` (§Configuração), `README.md:42`, `AGENTS.md` §7.5 | tirar da tela; logar no `app.logger`, não exibir |
| "a coleta roda na VPS" | `README.md:30-32` | remover "(VPS)" da barra de status; manter data/status |

**O que fica na UI:** título/tagline (`index.html:4-5`), barra de status com
data + status + mensagem da última coleta, KPIs, filtros, tabela (incl.
"Preços da coleta de …"), gráfico, captions de semântica de dados (tabela em
§1.6) e o link "Pular para a tabela".

**Decisão de layout:** o rodapé sai **sem substituto**. A procedência já está no
`<h1>` + tagline; um rodapé com uma linha de proveniência ("dados públicos do
Casa Santa Luzia") é redundante com a tagline e volta a convidar texto de infra.
Se o dono quiser manter algo, o lugar é a tagline, não um `<footer>` novo.

---

## 3. Mudanças em templates/CSS (PR de implementação)

1. **`dashboard/templates/base.html`** — apagar o bloco `<footer class="rodape">…</footer>`
   (`:162-165`) inteiro. Não deixar `<footer>` vazio: o elemento é o último filho
   de `.pagina`, e `.pagina` já tem `padding-bottom: 3rem` (`:28`), então o fim da
   página continua com respiro.
2. **`dashboard/templates/base.html`** — apagar `.rodape` e `.rodape code`
   (`:138-139`). Manter `.caption` (`:41`) e `.aviso, .info` (`:40`), que têm
   outros consumidores (ver §1.2). Resultado: nenhum seletor órfão, nenhum
   `<code>` sem estilo (não haverá mais `<code>` no app).
3. **`dashboard/templates/index.html`** — enxugar os três ramos da barra de status:
   - `:9` → "Nenhuma coleta registrada ainda. A coleta é diária, às 20h (horário de Brasília)."
   - `:11` → remover só o apêndice "Coleta diária às 20h (VPS)." (a data e o status já informam o frescor) **ou** trocá-lo por "Coleta diária às 20h (horário de Brasília)." — escolher **uma** forma e usar nos dois ramos.
   - `:13` → idem, preservando `{{ status.mensagem }}` (mensagem de falha vinda
     do banco é dado útil; ver `tests/test_dashboard_app.py` e o item B-5 de
     `docs/revisao-2026-10-29.md`).
4. **`dashboard/app.py:127-129`** — parar de repassar a mensagem crua de
   `ConfiguracaoAusente` à tela. Manter `mensagem` pública curta (ex.: "Painel
   temporariamente indisponível.") e **não** preencher `detalhe` com caminho de
   env; registrar `app.logger.error(erro, exc_info=True)` para o `journalctl` do
   serviço web. `scrapers/base.py` **não muda** (a mensagem detalhada continua
   útil no CLI/scraper; só deixa de ser renderizada).
5. **`dashboard/app.py:130-131` (erro de driver)** — decisão explícita: manter
   "Não consegui ler o banco" e trocar o detalhe cru por uma mensagem curta, com
   o driver no log. Isso muda o teste
   `tests/test_dashboard_app.py::test_banco_sem_schema_mostra_aviso_nao_traceback`
   (assert em `test_dashboard_app.py:198` hoje exige `"no such table" in pagina`)
   — ajustar a asserção para "não vaza detalhe técnico" e manter
   `"sqlalche.me" not in pagina`.
6. **`dashboard/app.py:496-498`** — "Banco ainda sem produtos. A primeira coleta
   preenche." (sem "da VPS"), com o horário no `detalhe` como hoje.
7. **`dashboard/app.py:253-258`** — corrigir o docstring de `_cards_visao`, que
   afirma "o log journalctl migrou para o rodapé (base.html)". Fica falso com a
   remoção; reescrever para "o log de operação está no README §Operação". Só
   documentação, nenhuma mudança de comportamento.
8. **`dashboard/templates/aviso.html`** — manter o template enxuto; opcionalmente
   dar `role="alert"` ao `<p class="erro">` (`:8`) para leitores de tela
   anunciarem a falha. Não criar seções/links de diagnóstico na página pública.

Nada em `dashboard/dados.py`, `scrapers/`, `tests/fixtures/` muda por causa disso.

---

## 4. `aviso.html`, acessibilidade e SEO

- **Semântica do aviso:** hoje a mesma página serve para erro de configuração,
  banco vazio e erro de driver (§1.4). Depois da mudança, os três casos viram
  mensagem pública curta + detalhe logado; o usuário não recebe mais instrução
  que só o dono pode executar.
- **Acessibilidade:** remover o `<footer>` não tira landmark de navegação (não há
  `<nav>` nem links nele); o link "Pular para a tabela" (`base.html:159`) e o
  foco visível (`:144-145`) ficam intactos. O `<code>` removido era o único
  elemento de código — não há perda de semântica para leitor de tela. Ao mexer em
  `aviso.html`, avaliar `role="alert"` (§3.8).
- **SEO:** o rodapé era conteúdo indexável com termos internos
  ("journalctl", "VPS", "banco", "cache"). Removê-lo reduz a superfície de
  informação de infraestrutura em buscadores. Não há `<meta name="description">`
  hoje; criar uma está fora do escopo (mudança de SEO, não de limpeza).
- **Cache/CDN:** a página não tem cache (`AGENTS.md` §7.4); a mudança aparece no
  próximo request após o redeploy do serviço web. Nenhuma invalidação extra.

---

## 5. Teste de regressão proposto (novo, no PR de implementação)

Barato e determinístico: varrer o HTML renderizado das rotas públicas e do
caminho de erro por vocabulário de operação. Esboço para
`tests/test_dashboard_app.py`:

```python
TERMOS_OPERACIONAIS = ("systemctl", "journalctl", "python -m", ".venv",
                       "DATABASE_URL", "EnvironmentFile", "git ", "curl",
                       "scripts/", "coffee.db")

def test_paginas_publicas_nao_expoem_comandos_operacionais(banco, monkeypatch):
    cliente = _client(monkeypatch, dados.carregar_produtos(banco),
                      dados.carregar_coletas(engine=banco))
    for url in ("/", "/tabela", "/evolucao", "/health"):
        html = cliente.get(url).text
        assert not [t for t in TERMOS_OPERACIONAIS if t in html], url
```

Cobrir também o caminho de erro (sem `DATABASE_URL`, banco vazio e banco sem
schema) com a mesma lista — é justamente onde o vazamento é maior (§1.4). A
lista acima é a mesma do checklist de verificação (§6); manter as duas
sincronizadas.

---

## 6. Passos de verificação

1. **Suíte inteira** (gate da stack; hoje `101 passed, 1 skipped`):
   ```bash
   .venv/bin/pytest
   ```
2. **Checagem no HTML real, não no fonte** — subir o painel e varrer as rotas:
   ```bash
   DATABASE_URL=sqlite:///$PWD/coffee.db .venv/bin/python -m dashboard.app
   # noutro terminal
   for u in / /tabela /evolucao /health; do
     echo "== $u"; curl -s "http://127.0.0.1:8401$u" \
       | grep -nE 'systemctl|journalctl|python -m|\.venv|DATABASE_URL|EnvironmentFile|git |curl|scripts/|coffee\.db'
   done
   ```
   Esperado: **nenhuma linha** em todas as rotas. (Se não houver `coffee.db`
   local, use a checagem via `test_client` do passo 1 — o teste da §5 cobre o
   mesmo vocabulário sem precisar de banco.)
3. **Caminho de erro**: subir **sem** `DATABASE_URL` e conferir `/` — deve mostrar
   mensagem curta, sem `DATABASE_URL`, `~/.config/…`, `EnvironmentFile` nem
   `journalctl`; o detalhe deve aparecer no log do processo, não na página.
4. **Página completa e fragmentos**: confirmar que `/` continua renderizando
   KPIs, filtros, tabela, evolução e o link "Pular para a tabela"; `/tabela` e
   `/evolucao` continuam trocando via htmx (os testes da suíte já cobrem).
5. **Regressão visual**: conferir o fim da página em `/` (sem buraco no rodapé)
   e a página de erro; regravar `docs/img/dashboard-evolucao.png` (rodapé) e
   `docs/img/dashboard-visao-geral.png` (“(VPS)”) — ver §7.
6. **Publicado** (só após deploy, pelo dono):
   ```bash
   curl -s https://coffee-monitor.mogus.fyi/ | grep -c journalctl   # esperado: 0
   curl -s https://coffee-monitor.mogus.fyi/health                  # ok
   ```

---

## 7. Riscos e dependências reversas

| Risco | Evidência | Mitigação |
|---|---|---|
| **Screenshots do README ficam desatualizadas** | `docs/img/dashboard-evolucao.png` (1440×900) tem, na base, "Dados coletados 1×/dia…" **e** "Falha na coleta? `journalctl …`"; é a imagem embutida em `README.md:17`. Além dela, `docs/img/dashboard-visao-geral.png` mostra na barra de status "Coleta diária às 20h **(VPS)**", que também sai (§3.3); só `dashboard-tabela.png` está imune | regravar/cortar as duas capturas no PR de implementação (a de evolução já perde o rodapé; a de visão geral perde o "(VPS)") |
| Docstring passa a mentir | `dashboard/app.py:257` diz que o `journalctl` "migrou para o rodapé (base.html)" | corrigir no mesmo PR (§3.7) |
| Perda de atalho de diagnóstico para o dono | o rodapé era o único lugar da UI com o comando | README §Operação e `AGENTS.md` §9 já têm o mesmo comando; nenhum dado novo é perdido |
| Teste acoplado ao vazamento | `tests/test_dashboard_app.py:198` exige `"no such table" in pagina` | ajustar a asserção junto com §3.5 (o teste passa a exigir o oposto) |
| Documentos de revisão antigos | `docs/revisao-2026-10-29.md` e `docs/plano-melhorias-dashboard-outubro-2026.md` revisaram o app **Streamlit** (ex.: `streamlit 1.65.0`, `AppTest`) e citam `app.py`/captions com linhas já obsoletas — confirmado lendo os dois arquivos; nenhum cita o rodapé | nenhuma edição necessária. O B-5 da revisão (mostrar `status.mensagem`) **já está atendido** por `index.html:13`; só não conflita com a limpeza |
| `AGENTS.md` §7.4 não fixa o rodapé | a seção descreve somente leitura, sem cache, filtros e layout por referência ao README | sem edição de contrato; se o dono quiser, uma linha "a UI não expõe comandos de operação" pode entrar em §7.4 no PR de implementação |
| Regressão silenciosa futura | qualquer template novo pode reintroduzir `journalctl` | teste da §5 no CI (`testes.yml` roda a mesma suíte) |
| Remover mais do que se deve | "VPS" aparece em 2 pontos legítimos de contexto (título do README e status) | remoção é textual e revisada item a item (§3), com diff pequeno |
| "VPS" no texto de dados | o status da home diz o **quando** (legítimo) e o **onde** (infra) na mesma frase | ao enxugar, preservar data/status/`mensagem`; só o "onde" sai (§3.3) |
| Escopo indevido | — | este PR não toca `scrapers/`, banco, timers, units nem `dashboard/dados.py`; o PR de implementação também não |

---

## 8. Fora de escopo

- Reescrever captions de semântica de dados (`_tabela.html`, `_evolucao.html`) —
  no máximo a menção a "histórico antigo" (P3, §1.6).
- Adicionar `<meta name="description">` / Open Graph.
- Página de status/diagnóstico pública (não existe; o `/health` responde `ok`).
- Logging estruturado do Flask: o PR de implementação só garante que o detalhe
  operacional vá para `app.logger` em vez da tela.
- Qualquer mudança em `scrapers/`, schema, `coletas`, units systemd ou túnel.

---

## 9. Checklist do PR de implementação

- [ ] rodapé e `.rodape`/`.rodape code` removidos (`base.html`)
- [ ] "(VPS)"/"roda na VPS" removidos da barra de status, mantendo data/status/mensagem
- [ ] `aviso.html` + `app.py`: erro público curto; `DATABASE_URL`, caminho de
      env e nome de tabela só no log
- [ ] docstring de `_cards_visao` corrigido
- [ ] teste de vocabulário operacional (rotas + caminho de erro) e ajuste de
      `test_banco_sem_schema_mostra_aviso_nao_traceback`
- [ ] `pytest` verde e saída colada no PR
- [ ] varredura `curl` das rotas com zero ocorrências (§6.2)
- [ ] `docs/img/dashboard-evolucao.png` e `docs/img/dashboard-visao-geral.png`
      regravadas (rodapé e “(VPS)”)
- [ ] diff sem mudanças em `scrapers/`, banco, timers
