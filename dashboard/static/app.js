(function () {
  "use strict";

  const ICONE_GRAFICO =
    '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">' +
    '<path d="M1.5 12.5 L5.5 8 L8.5 10.5 L14.5 3.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';

  const COLUNAS = [
    { id: "Nome", titulo: "Produto", campo: "nome" },
    { id: null, titulo: "Marca" },
    { id: "Peso", titulo: "Peso", campo: "peso_g" },
    { id: "Preço", titulo: "Preço", campo: "preco" },
    { id: null, titulo: "Ref.", ajuda: "Preço de referência (7 dias atrás ou primeira aparição)" },
    { id: "Variação", titulo: "Variação", campo: "variacao_pct",
      ajuda: "Contra a coleta de até 7 dias atrás (ou primeira aparição, para cafés novos)" },
    { id: null, titulo: "Piso",
      ajuda: "Quanto o preço atual está acima do menor preço já registrado (inclui promoções)" },
    { id: "R$/kg", titulo: "R$/kg", campo: "preco_por_kg" },
    { id: null, titulo: "Promo" },
  ];

  const state = {
    catalogo: null,
    historicoCache: new Map(),
    chart: null,
    filtros: {
      busca: "",
      marcas: [],
      pesos: [],
      torras: [],
      origens: [],
      precoMin: "",
      precoMax: "",
      kgMin: "",
      kgMax: "",
      promo: false,
    },
    marcaBusca: "",
    produtoBusca: "",
    ordenar: "Variação",
    direcao: "desc",
    produtoId: null,
    granularidade: "Dia",
    metrica: "pacote",
  };

  // --- Helpers de formatação e segurança ---

  function esc(valor) {
    return String(valor == null ? "" : valor)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function urlSegura(url) {
    if (typeof url !== "string") return "#";
    try {
      const parsed = new URL(url, window.location.origin);
      return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : "#";
    } catch {
      return "#";
    }
  }

  function norm(texto) {
    return String(texto || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase();
  }

  function fmtBRL(valor) {
    if (valor == null || !Number.isFinite(valor)) return "—";
    return valor.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
  }

  function fmtPct(valor) {
    if (valor == null || !Number.isFinite(valor)) return "—";
    const num = Math.abs(valor).toFixed(2).replace(".", ",");
    if (valor > 0) return `▲ +${num}%`;
    if (valor < 0) return `▼ -${num}%`;
    return `${num}%`;
  }

  function fmtPiso(valor) {
    if (valor == null || !Number.isFinite(valor)) return "—";
    if (Math.abs(valor) < 0.005) return "no piso";
    const sinal = valor >= 0 ? "+" : "-";
    return `${sinal}${Math.abs(valor).toFixed(2).replace(".", ",")}%`;
  }

  function fmtPeso(pesoG) {
    if (pesoG == null || !Number.isFinite(pesoG)) return "peso não informado";
    if (pesoG < 1000) return `${pesoG}g`;
    return `${(pesoG / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 2 })}kg`;
  }

  function fmtDataBR(isoDate) {
    if (!isoDate) return "";
    const parts = isoDate.slice(0, 10).split("-");
    if (parts.length !== 3) return isoDate;
    return `${parts[2]}/${parts[1]}/${parts[0]}`;
  }

  function fmtRelativo(iso) {
    if (!iso) return "";
    const ms = Date.now() - Date.parse(iso);
    if (!Number.isFinite(ms)) return "";
    const min = Math.floor(ms / 60000);
    if (min < 1) return "agora";
    if (min < 60) return `há ${min} min`;
    const h = Math.floor(min / 60);
    if (h < 48) return `há ${h} h`;
    return `há ${Math.floor(h / 24)} dias`;
  }

  function classeVariacao(v) {
    if (v == null || v === 0) return "";
    return v < 0 ? "queda" : "alta";
  }

  function parseNum(texto) {
    const t = String(texto || "").trim().replace(",", ".");
    if (!t) return null;
    const n = Number(t);
    return Number.isFinite(n) ? n : null;
  }

  function faixa(minTxt, maxTxt) {
    const lo = parseNum(minTxt);
    const hi = parseNum(maxTxt);
    if (lo == null && hi == null) return null;
    if (lo != null && hi != null) return lo === hi ? null : [lo, hi];
    if (lo != null) return [lo, Infinity];
    return [-Infinity, hi];
  }

  // --- Estado <-> URL ---

  function lerURL() {
    const p = new URLSearchParams(window.location.search);
    state.filtros.busca = p.get("busca") || "";
    state.filtros.marcas = p.getAll("marca");
    state.filtros.pesos = p.getAll("peso").map(Number).filter(Number.isFinite);
    state.filtros.torras = p.getAll("torra");
    state.filtros.origens = p.getAll("origem");
    state.filtros.precoMin = p.get("preco_min") || "";
    state.filtros.precoMax = p.get("preco_max") || "";
    state.filtros.kgMin = p.get("kg_min") || "";
    state.filtros.kgMax = p.get("kg_max") || "";
    state.filtros.promo = p.get("promo") === "1";

    const ord = p.get("ordenar");
    if (ord && COLUNAS.some(c => c.id === ord)) state.ordenar = ord;
    state.direcao = p.get("direcao") === "asc" ? "asc" : "desc";

    const pid = parseNum(p.get("produto_id"));
    state.produtoId = pid != null ? Math.trunc(pid) : null;

    const gran = p.get("granularidade");
    if (gran === "Dia" || gran === "Semana" || gran === "Mês") state.granularidade = gran;
    const met = p.get("metrica");
    if (met === "pacote" || met === "kg") state.metrica = met;
  }

  function escreverURL() {
    const p = new URLSearchParams();
    const f = state.filtros;
    if (f.busca.trim()) p.set("busca", f.busca.trim());
    f.marcas.forEach(v => p.append("marca", v));
    f.pesos.forEach(v => p.append("peso", String(v)));
    f.torras.forEach(v => p.append("torra", v));
    f.origens.forEach(v => p.append("origem", v));
    if (f.precoMin.trim()) p.set("preco_min", f.precoMin.trim());
    if (f.precoMax.trim()) p.set("preco_max", f.precoMax.trim());
    if (f.kgMin.trim()) p.set("kg_min", f.kgMin.trim());
    if (f.kgMax.trim()) p.set("kg_max", f.kgMax.trim());
    if (f.promo) p.set("promo", "1");
    if (state.ordenar !== "Variação") p.set("ordenar", state.ordenar);
    if (state.direcao !== "desc") p.set("direcao", state.direcao);
    if (state.produtoId != null) p.set("produto_id", String(state.produtoId));
    if (state.granularidade !== "Dia") p.set("granularidade", state.granularidade);
    if (state.metrica !== "pacote") p.set("metrica", state.metrica);

    const qs = p.toString();
    const destino = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
    window.history.replaceState(null, "", destino);
  }

  // --- Filtragem e ordenação ---

  function filtrarProdutos() {
    const f = state.filtros;
    const termo = norm(f.busca.trim());
    const marcas = f.marcas.length ? new Set(f.marcas) : null;
    const pesos = f.pesos.length ? new Set(f.pesos) : null;
    const torras = f.torras.length ? new Set(f.torras) : null;
    const origens = f.origens.length ? new Set(f.origens) : null;
    const fPreco = faixa(f.precoMin, f.precoMax);
    const fKg = faixa(f.kgMin, f.kgMax);

    return state.catalogo.produtos.filter(prod => {
      if (termo && !norm(prod.nome).includes(termo)) return false;
      if (marcas && !marcas.has(prod.marca)) return false;
      if (pesos && !pesos.has(prod.peso_g)) return false;
      if (torras && !torras.has(prod.torra)) return false;
      if (origens && !origens.has(prod.origem)) return false;
      if (fPreco && prod.preco != null && (prod.preco < fPreco[0] || prod.preco > fPreco[1])) return false;
      if (fKg && prod.preco_por_kg != null && (prod.preco_por_kg < fKg[0] || prod.preco_por_kg > fKg[1])) return false;
      if (f.promo && !prod.em_promocao) return false;
      return true;
    });
  }

  function ordenarProdutos(lista) {
    const col = COLUNAS.find(c => c.id === state.ordenar) || COLUNAS[5];
    const mult = state.direcao === "asc" ? 1 : -1;
    return lista.slice().sort((a, b) => {
      const va = a[col.campo];
      const vb = b[col.campo];
      const aNull = va == null;
      const bNull = vb == null;
      if (aNull && bNull) return a.nome.localeCompare(b.nome, "pt-BR");
      if (aNull) return 1;
      if (bNull) return -1;
      if (typeof va === "string") return mult * va.localeCompare(vb, "pt-BR");
      return mult * (va - vb);
    });
  }

  function contarFiltrosAtivos() {
    const f = state.filtros;
    let n = 0;
    if (f.busca.trim()) n++;
    n += f.marcas.length + f.pesos.length + f.torras.length + f.origens.length;
    if (faixa(f.precoMin, f.precoMax)) n++;
    if (faixa(f.kgMin, f.kgMax)) n++;
    if (f.promo) n++;
    return n;
  }

  // --- Renderização ---

  function renderStatus() {
    const el = document.getElementById("status-coleta");
    const st = state.catalogo.status;
    if (st.vazio) {
      el.className = "status";
      el.textContent = "Nenhuma coleta registrada ainda (diária às 8h BRT).";
      return;
    }
    const rel = fmtRelativo(st.iso);
    const relTxt = rel ? ` — ${rel}` : "";
    if (st.ok) {
      el.className = "status";
      el.innerHTML = `Última coleta: ${esc(st.quando)} (Brasília)${esc(relTxt)} · status <strong>ok</strong>`;
    } else {
      el.className = "status erro";
      const extra = st.mensagem ? ` ${esc(st.mensagem)}` : "";
      el.innerHTML = `Última coleta: ${esc(st.quando)} (Brasília)${esc(relTxt)} · status <strong>${esc(st.status)}</strong>.${extra}`;
    }
  }

  function extremo(par, sinal, vazio) {
    if (!par) return { valor: "—", nome: "", ajuda: "Precisa de pelo menos duas coletas", visivel: true };
    const [nome, v] = par;
    if ((sinal < 0 && v < 0) || (sinal > 0 && v > 0)) {
      return { valor: fmtPct(v), nome, ajuda: nome, visivel: false };
    }
    return { valor: "—", nome: "", ajuda: vazio, visivel: true };
  }

  function renderKPIs() {
    const r = state.catalogo.resumo;
    const queda = extremo(r.maior_queda, -1, "Nenhum preço caiu nos últimos 7 dias");
    const alta = extremo(r.maior_alta, +1, "Nenhum preço subiu nos últimos 7 dias");
    const itens = [
      { id: "ativos", rotulo: "Produtos ativos", valor: String(r.ativos), ajuda: "" },
      { id: "promocoes", rotulo: "Em promoção", valor: String(r.promocoes), ajuda: "" },
      { id: "kg_mediano", rotulo: "R$/kg mediano", valor: fmtBRL(r.preco_por_kg_mediano),
        ajuda: "Mediana do preço por quilo (evita distorção de nanolotes)" },
      { id: "maior_queda", rotulo: "Maior queda", ...queda },
      { id: "maior_alta", rotulo: "Maior alta", ...alta },
      { id: "inativos", rotulo: "Fora da listagem", valor: String(r.inativos),
        ajuda: "Produtos que não aparecem mais na categoria" },
    ];
    document.getElementById("kpis").innerHTML = itens.map(k => {
      const cls = k.valor.includes("▼") ? "queda" : k.valor.includes("▲") ? "alta" : "";
      const title = k.ajuda ? ` title="${esc(k.ajuda)}"` : "";
      const nome = k.nome ? `<span class="kpi-nome">${esc(k.nome)}</span>` : "";
      const ajuda = k.visivel && k.ajuda ? `<span class="kpi-ajuda">${esc(k.ajuda)}</span>` : "";
      return `<div class="kpi" data-kpi="${esc(k.id)}"${title}>` +
        `<span class="kpi-label">${esc(k.rotulo)}</span>` +
        `<span class="kpi-valor ${cls}">${esc(k.valor)}</span>${nome}${ajuda}</div>`;
    }).join("");
  }

  function botaoGrafico(pid, nome, visivel) {
    if (!visivel) return "";
    return `<button type="button" class="ver-evolucao" data-produto="${pid}" ` +
      `title="Ver evolução de preço" aria-label="Ver evolução de ${esc(nome)}">${ICONE_GRAFICO}</button>`;
  }

  function renderCard(titulo, itens, vazio, tipo) {
    const limite = 5;
    const visiveis = itens.slice(0, limite);
    const mais = Math.max(0, itens.length - limite);
    const corpo = visiveis.map(item => {
      const nomePeso = `${item.nome} (${fmtPeso(item.peso_g)})`;
      let destaque = "";
      let detalhe = "";
      if (tipo === "variacao") {
        destaque = `<span class="${classeVariacao(item.variacao_pct)}">${esc(fmtPct(item.variacao_pct))}</span>`;
        detalhe = `${esc(fmtBRL(item.preco_referencia))} → <strong>${esc(fmtBRL(item.preco))}</strong>`;
      } else if (tipo === "piso") {
        destaque = item.pct_sobre_piso == null || Math.abs(item.pct_sobre_piso) < 0.005
          ? `no <strong>piso histórico</strong>`
          : `<strong>${esc(fmtPct(item.pct_sobre_piso))}</strong> acima do piso`;
        detalhe = esc(fmtBRL(item.preco));
      } else if (tipo === "promo") {
        const off = item.preco_original > 0
          ? Math.round(100 * (1 - item.preco / item.preco_original))
          : 0;
        destaque = `<span class="badge-promo">${off}% off</span>`;
        detalhe = `de ${esc(fmtBRL(item.preco_original))} por <strong>${esc(fmtBRL(item.preco))}</strong> · ${esc(fmtBRL(item.preco_por_kg))}/kg`;
      }
      return `<div class="item-card">` +
        `<div class="item-cab">` +
        `<a href="${esc(urlSegura(item.url))}" target="_blank" rel="noopener" class="item-nome">${esc(nomePeso)}</a>` +
        `${botaoGrafico(item.id, item.nome, item.plotavel)}` +
        `</div>` +
        `<span class="item-destaque">${destaque}</span>` +
        `<span class="item-detalhe">${detalhe}</span>` +
        `</div>`;
    }).join("");

    const rodape = mais
      ? `<p class="caption card-mais"><a href="#tabela">+ ${mais} outro(s)</a> na tabela</p>`
      : "";
    const msgVazio = !visiveis.length ? `<p class="caption">${esc(vazio)}</p>` : "";
    return `<div class="card${visiveis.length ? "" : " card-vazio"}"><h3>${esc(titulo)}</h3>${corpo}${rodape}${msgVazio}</div>`;
  }

  function renderVisaoGeral() {
    const blocos = state.catalogo.cards;
    document.getElementById("cards-principais").innerHTML = [
      renderCard("Maiores quedas", blocos.quedas, "Nenhuma queda nos últimos 7 dias.", "variacao"),
      renderCard("Maiores altas", blocos.altas, "Nenhuma alta nos últimos 7 dias.", "variacao"),
      renderCard("Mais perto do piso", blocos.perto_piso, "Sem histórico suficiente para o piso.", "piso"),
      renderCard(`Promoções ativas (${blocos.promocoes.length})`, blocos.promocoes, "Nenhuma promoção ativa no momento.", "promo"),
    ].join("");

    const faixaNov = document.getElementById("novidades-faixa");
    const nov = blocos.novidades || [];
    faixaNov.hidden = false;
    if (!nov.length) {
      faixaNov.innerHTML = `<div class="novidades-topo"><h3>Novidades (últimos 3 dias)</h3>` +
        `<span class="caption">Nenhum produto novo na listagem nos últimos 3 dias.</span></div>`;
    } else {
      const lim = nov.slice(0, 6);
      const extra = nov.length > lim.length ? `<span class="caption">+ ${nov.length - lim.length} na tabela</span>` : "";
      const itemsHtml = lim.map(item =>
        `<div class="novidade-item">` +
        `<a href="${esc(urlSegura(item.url))}" target="_blank" rel="noopener" class="item-nome">${esc(item.nome)} (${esc(fmtPeso(item.peso_g))})</a>` +
        `<span class="item-detalhe"><strong>${esc(fmtBRL(item.preco))}</strong> · apareceu em ${esc(fmtDataBR(item.primeira_visao))}</span>` +
        `</div>`
      ).join("");
      faixaNov.innerHTML = `<div class="novidades-topo"><h3>Novidades (últimos 3 dias · ${nov.length})</h3>${extra}</div>` +
        `<div class="novidades-lista">${itemsHtml}</div>`;
    }
    document.getElementById("visao-geral").hidden = false;
  }

  function contar(produtos, chave) {
    const mapa = new Map();
    for (const p of produtos) {
      const v = p[chave];
      if (v == null || v === "") continue;
      mapa.set(v, (mapa.get(v) || 0) + 1);
    }
    return mapa;
  }

  function renderControlesFiltros() {
    const prods = state.catalogo.produtos;

    // Pesos em ordem numérica (não alfabética!)
    const cPesos = contar(prods, "peso_g");
    const pesosOrd = Array.from(cPesos.keys()).sort((a, b) => a - b);
    document.getElementById("f-pesos").innerHTML = pesosOrd.map(peso => {
      const chk = state.filtros.pesos.includes(peso) ? " checked" : "";
      return `<label class="chip"><input type="checkbox" name="peso" value="${peso}"${chk}>` +
        `${esc(fmtPeso(peso))} <span class="conta">(${cPesos.get(peso)})</span></label>`;
    }).join("");

    // Torras
    const cTorras = contar(prods, "torra");
    const torrasOrd = Array.from(cTorras.keys()).sort((a, b) => a.localeCompare(b, "pt-BR"));
    document.getElementById("grupo-torra").hidden = torrasOrd.length === 0;
    document.getElementById("f-torras").innerHTML = torrasOrd.map(t => {
      const chk = state.filtros.torras.includes(t) ? " checked" : "";
      return `<label class="chip"><input type="checkbox" name="torra" value="${esc(t)}"${chk}>` +
        `${esc(t)} <span class="conta">(${cTorras.get(t)})</span></label>`;
    }).join("");

    // Origens (collapsible, closed by default unless filtered)
    const cOrigens = contar(prods, "origem");
    const origensOrd = Array.from(cOrigens.keys()).sort((a, b) => a.localeCompare(b, "pt-BR"));
    document.getElementById("grupo-origem").hidden = origensOrd.length === 0;
    if (state.filtros.origens.length) document.getElementById("grupo-origem").open = true;
    document.getElementById("f-origens").innerHTML = origensOrd.map(o => {
      const chk = state.filtros.origens.includes(o) ? " checked" : "";
      return `<label><input type="checkbox" name="origem" value="${esc(o)}"${chk}> ` +
        `<span>${esc(o)}</span> <span class="conta">(${cOrigens.get(o)})</span></label>`;
    }).join("");

    // Marcas (collapsible, closed by default unless filtered, searchable)
    renderListaMarcas();
    if (state.filtros.marcas.length) document.getElementById("grupo-marca").open = true;

    // Placeholders de faixa
    const precos = prods.map(p => p.preco).filter(v => v != null);
    const kgs = prods.map(p => p.preco_por_kg).filter(v => v != null);
    if (precos.length) {
      document.getElementById("f-preco-min").placeholder = String(Math.floor(Math.min(...precos)));
      document.getElementById("f-preco-max").placeholder = String(Math.ceil(Math.max(...precos)));
    }
    if (kgs.length) {
      document.getElementById("f-kg-min").placeholder = String(Math.floor(Math.min(...kgs)));
      document.getElementById("f-kg-max").placeholder = String(Math.ceil(Math.max(...kgs)));
    }

    // Valores iniciais da URL
    document.getElementById("f-busca").value = state.filtros.busca;
    document.getElementById("f-preco-min").value = state.filtros.precoMin;
    document.getElementById("f-preco-max").value = state.filtros.precoMax;
    document.getElementById("f-kg-min").value = state.filtros.kgMin;
    document.getElementById("f-kg-max").value = state.filtros.kgMax;
    document.getElementById("f-promo").checked = state.filtros.promo;
  }

  function renderListaMarcas() {
    const cMarcas = contar(state.catalogo.produtos, "marca");
    const termo = norm(state.marcaBusca.trim());
    const marcasOrd = Array.from(cMarcas.keys())
      .filter(m => !termo || norm(m).includes(termo))
      .sort((a, b) => a.localeCompare(b, "pt-BR"));
    document.getElementById("f-marcas").innerHTML = marcasOrd.length
      ? marcasOrd.map(m => {
          const chk = state.filtros.marcas.includes(m) ? " checked" : "";
          return `<label><input type="checkbox" name="marca" value="${esc(m)}"${chk}> ` +
            `<span>${esc(m)}</span> <span class="conta">(${cMarcas.get(m)})</span></label>`;
        }).join("")
      : `<span class="caption">Nenhuma marca encontrada.</span>`;
    atualizarResumosFiltros();
  }

  function atualizarResumosFiltros() {
    const totalMarcas = contar(state.catalogo.produtos, "marca").size;
    const selMarcas = state.filtros.marcas.length;
    document.getElementById("marca-resumo").textContent = selMarcas
      ? `(${selMarcas} de ${totalMarcas})`
      : `(${totalMarcas})`;

    const totalOrigens = contar(state.catalogo.produtos, "origem").size;
    const selOrigens = state.filtros.origens.length;
    document.getElementById("origem-resumo").textContent = selOrigens
      ? `(${selOrigens} de ${totalOrigens})`
      : `(${totalOrigens})`;

    const ativos = contarFiltrosAtivos();
    const badge = document.getElementById("filtros-ativos-badge");
    badge.hidden = ativos === 0;
    badge.textContent = ativos === 1 ? "1 ativo" : `${ativos} ativos`;
  }

  function renderTabela(filtrado) {
    const total = state.catalogo.produtos.length;
    document.getElementById("tabela-contador").textContent = `${filtrado.length} de ${total} ativos`;

    // Aviso de faixas invertidas
    const avisos = [];
    const fp = faixa(state.filtros.precoMin, state.filtros.precoMax);
    if (fp && Number.isFinite(fp[0]) && Number.isFinite(fp[1]) && fp[0] > fp[1]) {
      avisos.push("Faixa de preço invertida (mínimo maior que o máximo): nenhum produto pode aparecer.");
    }
    const fk = faixa(state.filtros.kgMin, state.filtros.kgMax);
    if (fk && Number.isFinite(fk[0]) && Number.isFinite(fk[1]) && fk[0] > fk[1]) {
      avisos.push("Faixa de R$/kg invertida (mínimo maior que o máximo): nenhum produto pode aparecer.");
    }
    document.getElementById("avisos-faixa").innerHTML = avisos
      .map(a => `<p class="info">${esc(a)}</p>`).join("");

    // Cabeçalhos
    document.getElementById("tabela-head").innerHTML = "<tr>" + COLUNAS.map(c => {
      const ativa = c.id && c.id === state.ordenar;
      const ariaSort = ativa ? ` aria-sort="${state.direcao === "asc" ? "ascending" : "descending"}"` : "";
      const title = c.ajuda ? ` title="${esc(c.ajuda)}"` : "";
      const seta = ativa ? (state.direcao === "asc" ? " ↑" : " ↓") : "";
      const inner = c.id
        ? `<button type="button" class="ordena" data-ordenar="${esc(c.id)}">${esc(c.titulo)}${seta}</button>`
        : esc(c.titulo);
      return `<th${ativa ? ' class="ativa"' : ""}${title}${ariaSort}>${inner}</th>`;
    }).join("") + "</tr>";

    // Linhas
    const ordenado = ordenarProdutos(filtrado);
    document.getElementById("tabela-body").innerHTML = ordenado.map(l => {
      const metaPartes = [];
      if (l.origem) metaPartes.push(l.origem);
      if (l.torra) metaPartes.push(`torra ${l.torra}`);
      const metaHtml = metaPartes.length
        ? `<span class="produto-meta">${esc(metaPartes.join(" · "))}</span>`
        : "";
      const varTxt = fmtPct(l.variacao_pct);
      const varCls = [classeVariacao(l.variacao_pct), varTxt === "0,00%" ? "var-zero" : ""]
        .filter(Boolean).join(" ");
      const pisoTxt = fmtPiso(l.pct_sobre_piso);
      const promoHtml = l.em_promocao
        ? `<span class="badge-promo">oferta</span>`
        : `<span class="sem-promo">—</span>`;

      return `<tr>` +
        `<td class="produto"><div class="produto-cel">` +
        `<div class="produto-info">` +
        `<a href="${esc(urlSegura(l.url))}" target="_blank" rel="noopener">${esc(l.nome)}</a>` +
        `${metaHtml}` +
        `</div>` +
        `${botaoGrafico(l.id, l.nome, l.dias_historico >= 2)}` +
        `</div></td>` +
        `<td>${esc(l.marca || "—")}</td>` +
        `<td>${esc(fmtPeso(l.peso_g))}</td>` +
        `<td>${esc(fmtBRL(l.preco))}</td>` +
        `<td>${esc(fmtBRL(l.preco_referencia))}</td>` +
        `<td class="${varCls}">${esc(varTxt)}</td>` +
        `<td${pisoTxt === "no piso" ? ' class="piso-no"' : ""}>${esc(pisoTxt)}</td>` +
        `<td>${esc(fmtBRL(l.preco_por_kg))}</td>` +
        `<td>${promoHtml}</td>` +
        `</tr>`;
    }).join("");

    document.getElementById("tabela-vazio").hidden = ordenado.length > 0;

    // Captions
    const coletas = filtrado.map(p => p.atualizado_em).filter(Boolean).sort();
    document.getElementById("tabela-coleta").textContent = coletas.length
      ? `Preços da coleta de ${coletas[coletas.length - 1]} (horário de Brasília).`
      : "";

    let janela = "";
    if (filtrado.length) {
      const datas = Array.from(new Set(filtrado.map(p => p.data_referencia).filter(Boolean)));
      const comRef = filtrado.filter(p => p.data_referencia);
      const soPrimeira = comRef.length > 0 && comRef.every(p => p.referencia_e_primeira);
      if (datas.length === 1 && !soPrimeira) {
        janela = `Variação contra a coleta de ${fmtDataBR(datas[0])} (a mais recente com pelo menos 7 dias).`;
      } else if (datas.length === 1) {
        janela = `Variação desde a primeira aparição (${fmtDataBR(datas[0])}).`;
      } else {
        janela = "Variação contra a coleta de até 7 dias atrás; cafés mais novos comparam com a primeira aparição.";
      }
    }
    document.getElementById("tabela-janela").textContent = janela;
  }

  // --- Gráfico Chart.js ---

  function escolherProdutoPadrao(plotaveis) {
    if (!plotaveis.length) return null;
    const ordenado = plotaveis.slice().sort((a, b) => {
      const ma = a.variacao_pct == null ? -1 : Math.abs(a.variacao_pct);
      const mb = b.variacao_pct == null ? -1 : Math.abs(b.variacao_pct);
      if (mb !== ma) return mb - ma;
      return a.nome.localeCompare(b.nome, "pt-BR");
    });
    return ordenado[0].id;
  }

  function chaveSemanaISO(isoDate) {
    const [y, m, d] = isoDate.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    const dia = dt.getUTCDay() || 7;
    dt.setUTCDate(dt.getUTCDate() - (dia - 1));
    return dt.toISOString().slice(0, 10);
  }

  function agregarSerie(pontos, pesoG, granularidade, metrica) {
    const grupos = new Map();
    for (const pt of pontos) {
      let chave = pt.d;
      if (granularidade === "Semana") chave = chaveSemanaISO(pt.d);
      else if (granularidade === "Mês") chave = pt.d.slice(0, 7);

      const valor = metrica === "kg" && pesoG ? (pt.p / pesoG) * 1000 : pt.p;
      if (!grupos.has(chave)) grupos.set(chave, { soma: 0, n: 0, promo: false });
      const g = grupos.get(chave);
      g.soma += valor;
      g.n += 1;
      if (pt.pr) g.promo = true;
    }

    return Array.from(grupos.entries())
      .sort((a, b) => a[0].localeCompare(b[0]))
      .map(([chave, g]) => ({
        chave,
        label: granularidade === "Mês"
          ? `${chave.slice(5, 7)}/${chave.slice(0, 4)}`
          : fmtDataBR(chave),
        valor: g.soma / g.n,
        promo: g.promo,
      }));
  }

  const pisoHistoricoPlugin = {
    id: "pisoHistorico",
    afterDatasetsDraw(chart, _args, opts) {
      if (!opts || opts.valor == null || !Number.isFinite(opts.valor)) return;
      const yScale = chart.scales.y;
      const area = chart.chartArea;
      if (!yScale || !area) return;
      const y = yScale.getPixelForValue(opts.valor);
      if (y < area.top - 2 || y > area.bottom + 2) return;

      const ctx = chart.ctx;
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "#a8a29e";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(area.left, y);
      ctx.lineTo(area.right, y);
      ctx.stroke();

      ctx.setLineDash([]);
      ctx.fillStyle = "#a8a29e";
      ctx.font = "11px system-ui, -apple-system, sans-serif";
      ctx.textAlign = "right";
      const texto = `piso histórico · ${fmtBRL(opts.valor)}`;
      const yTexto = y > area.top + 18 ? y - 6 : y + 14;
      ctx.fillText(texto, area.right - 2, yTexto);
      ctx.restore();
    },
  };

  async function carregarHistorico(pid) {
    if (state.historicoCache.has(pid)) return state.historicoCache.get(pid);
    const resp = await fetch(`historico/${pid}.json`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const dados = await resp.json();
    state.historicoCache.set(pid, dados);
    return dados;
  }

  function destruirGrafico() {
    if (state.chart) {
      state.chart.destroy();
      state.chart = null;
    }
  }

  async function renderEvolucao(filtrado) {
    const vazioEl = document.getElementById("evolucao-vazio");
    const uiEl = document.getElementById("evolucao-ui");
    const infoEl = document.getElementById("evolucao-info");
    const chartWrap = document.getElementById("chart-wrap");

    if (!filtrado.length) {
      destruirGrafico();
      vazioEl.textContent = "Nenhum produto no filtro atual.";
      vazioEl.hidden = false;
      uiEl.hidden = true;
      return;
    }

    const plotaveis = filtrado.filter(p => p.dias_historico >= 2);
    if (!plotaveis.length) {
      destruirGrafico();
      vazioEl.textContent = "Nenhum café do filtro atual tem duas coletas em dias distintos.";
      vazioEl.hidden = false;
      uiEl.hidden = true;
      return;
    }

    vazioEl.hidden = true;
    uiEl.hidden = false;

    const plotavelIds = new Set(plotaveis.map(p => p.id));
    if (state.produtoId == null || !plotavelIds.has(state.produtoId)) {
      state.produtoId = escolherProdutoPadrao(plotaveis);
    }

    const termoProd = norm(state.produtoBusca.trim());
    const opcoes = plotaveis.filter(
      p => !termoProd || norm(p.rotulo).includes(termoProd) || p.id === state.produtoId
    );
    const sel = document.getElementById("e-produto");
    sel.innerHTML = opcoes
      .map(p => `<option value="${p.id}"${p.id === state.produtoId ? " selected" : ""}>${esc(p.rotulo)}</option>`)
      .join("");

    const escolhido = plotaveis.find(p => p.id === state.produtoId);
    const semPeso = escolhido.peso_g == null;
    const labelKg = document.getElementById("opt-metrica-kg");
    const radioKg = labelKg.querySelector("input");
    radioKg.disabled = semPeso;
    labelKg.classList.toggle("desabilitado", semPeso);
    if (semPeso && state.metrica === "kg") state.metrica = "pacote";

    document.querySelectorAll('input[name="granularidade"]').forEach(r => {
      r.checked = r.value === state.granularidade;
    });
    document.querySelectorAll('input[name="metrica"]').forEach(r => {
      r.checked = r.value === state.metrica;
    });

    if (semPeso) {
      infoEl.textContent = "Produto sem peso cadastrado — exibindo apenas o preço do pacote.";
      infoEl.hidden = false;
    } else {
      infoEl.hidden = true;
    }

    const pidPedido = state.produtoId;
    let historico;
    try {
      historico = await carregarHistorico(pidPedido);
    } catch {
      if (state.produtoId !== pidPedido) return;
      destruirGrafico();
      chartWrap.hidden = true;
      infoEl.textContent = "Não consegui carregar o histórico deste produto.";
      infoEl.hidden = false;
      return;
    }
    if (state.produtoId !== pidPedido) return;

    chartWrap.hidden = false;
    const serie = agregarSerie(historico.pontos, escolhido.peso_g, state.granularidade, state.metrica);
    const valoresBrutos = historico.pontos.map(pt =>
      state.metrica === "kg" && escolhido.peso_g ? (pt.p / escolhido.peso_g) * 1000 : pt.p
    );
    const piso = Math.min(...valoresBrutos);
    const valoresPlot = serie.map(s => s.valor);
    const minVal = Math.min(...valoresPlot, piso);
    const maxVal = Math.max(...valoresPlot, piso);
    const span = maxVal - minVal;
    const decimais = span >= 2 ? 0 : 2;

    const canvas = document.getElementById("grafico-evolucao");
    const ctx = canvas.getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, 0, chartWrap.clientHeight || 360);
    grad.addColorStop(0, "rgba(245, 192, 122, 0.22)");
    grad.addColorStop(1, "rgba(245, 192, 122, 0.00)");

    destruirGrafico();
    state.chart = new Chart(ctx, {
      type: "line",
      data: {
        labels: serie.map(s => s.label),
        datasets: [{
          label: state.metrica === "kg" ? "Preço por quilo" : "Preço do pacote",
          data: valoresPlot,
          borderColor: "#f5c07a",
          borderWidth: 2.5,
          backgroundColor: grad,
          fill: true,
          tension: 0,
          pointRadius: serie.map(s => (s.promo ? 6 : 3.5)),
          pointHoverRadius: serie.map(s => (s.promo ? 8 : 6)),
          pointStyle: serie.map(s => (s.promo ? "rectRot" : "circle")),
          pointBackgroundColor: serie.map(s => (s.promo ? "#3fb950" : "#f5c07a")),
          pointBorderColor: "#1c1917",
          pointBorderWidth: 1.5,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        animation: { duration: 180 },
        plugins: {
          legend: { display: false },
          pisoHistorico: { valor: piso },
          tooltip: {
            backgroundColor: "#292524",
            borderColor: "#57534e",
            borderWidth: 1,
            titleColor: "#e7e5e4",
            bodyColor: "#e7e5e4",
            padding: 10,
            displayColors: false,
            callbacks: {
              label(context) {
                const pt = serie[context.dataIndex];
                return fmtBRL(pt.valor) + (pt.promo ? " · promoção ◆" : "");
              },
            },
          },
        },
        scales: {
          x: {
            ticks: { color: "#a8a29e", maxRotation: 0, autoSkipPadding: 18 },
            grid: { color: "rgba(168, 162, 158, 0.10)" },
            border: { color: "#44403c" },
          },
          y: {
            ...(span > 0
              ? { grace: "15%" }
              : {
                  min: Math.max(0, Math.floor(minVal - Math.max(1, maxVal * 0.05))),
                  max: Math.ceil(maxVal + Math.max(1, maxVal * 0.05)),
                }),
            ticks: {
              color: "#a8a29e",
              callback(val) {
                return "R$ " + Number(val).toLocaleString("pt-BR", {
                  minimumFractionDigits: decimais,
                  maximumFractionDigits: decimais,
                });
              },
            },
            grid: { color: "rgba(168, 162, 158, 0.14)" },
            border: { display: false },
          },
        },
      },
      plugins: [pisoHistoricoPlugin],
    });
  }

  function atualizarTudo() {
    atualizarResumosFiltros();
    const filtrado = filtrarProdutos();
    renderTabela(filtrado);
    renderEvolucao(filtrado);
    escreverURL();
  }

  // --- Eventos ---

  function vincularEventos() {
    let timerBusca = null;
    document.getElementById("f-busca").addEventListener("input", ev => {
      clearTimeout(timerBusca);
      state.filtros.busca = ev.target.value;
      timerBusca = setTimeout(atualizarTudo, 120);
    });

    document.getElementById("f-marca-busca").addEventListener("input", ev => {
      state.marcaBusca = ev.target.value;
      renderListaMarcas();
    });

    document.getElementById("filtros").addEventListener("change", ev => {
      const t = ev.target;
      if (t.name === "marca") {
        state.filtros.marcas = t.checked
          ? [...new Set([...state.filtros.marcas, t.value])]
          : state.filtros.marcas.filter(v => v !== t.value);
      } else if (t.name === "peso") {
        const val = Number(t.value);
        state.filtros.pesos = t.checked
          ? [...new Set([...state.filtros.pesos, val])]
          : state.filtros.pesos.filter(v => v !== val);
      } else if (t.name === "torra") {
        state.filtros.torras = t.checked
          ? [...new Set([...state.filtros.torras, t.value])]
          : state.filtros.torras.filter(v => v !== t.value);
      } else if (t.name === "origem") {
        state.filtros.origens = t.checked
          ? [...new Set([...state.filtros.origens, t.value])]
          : state.filtros.origens.filter(v => v !== t.value);
      } else if (t.name === "promo") {
        state.filtros.promo = t.checked;
      } else {
        return;
      }
      atualizarTudo();
    });

    ["f-preco-min", "f-preco-max", "f-kg-min", "f-kg-max"].forEach(id => {
      document.getElementById(id).addEventListener("input", ev => {
        const mapa = {
          "f-preco-min": "precoMin",
          "f-preco-max": "precoMax",
          "f-kg-min": "kgMin",
          "f-kg-max": "kgMax",
        };
        state.filtros[mapa[id]] = ev.target.value;
        atualizarTudo();
      });
    });

    document.getElementById("limpar-filtros").addEventListener("click", () => {
      state.filtros = {
        busca: "", marcas: [], pesos: [], torras: [], origens: [],
        precoMin: "", precoMax: "", kgMin: "", kgMax: "", promo: false,
      };
      state.marcaBusca = "";
      document.getElementById("f-marca-busca").value = "";
      renderControlesFiltros();
      atualizarTudo();
    });

    document.getElementById("tabela-head").addEventListener("click", ev => {
      const btn = ev.target.closest("button[data-ordenar]");
      if (!btn) return;
      const novaCol = btn.dataset.ordenar;
      if (state.ordenar === novaCol) {
        state.direcao = state.direcao === "asc" ? "desc" : "asc";
      } else {
        state.ordenar = novaCol;
        state.direcao = novaCol === "Nome" ? "asc" : "desc";
      }
      atualizarTudo();
    });

    document.body.addEventListener("click", ev => {
      const btn = ev.target.closest(".ver-evolucao");
      if (!btn) return;
      state.produtoId = Number(btn.dataset.produto);
      state.produtoBusca = "";
      document.getElementById("e-busca").value = "";
      atualizarTudo();
      document.getElementById("evolucao").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    document.getElementById("e-busca").addEventListener("input", ev => {
      state.produtoBusca = ev.target.value;
      renderEvolucao(filtrarProdutos());
    });

    document.getElementById("e-produto").addEventListener("change", ev => {
      state.produtoId = Number(ev.target.value);
      escreverURL();
      renderEvolucao(filtrarProdutos());
    });

    document.querySelectorAll('input[name="granularidade"]').forEach(r => {
      r.addEventListener("change", ev => {
        if (!ev.target.checked) return;
        state.granularidade = ev.target.value;
        escreverURL();
        renderEvolucao(filtrarProdutos());
      });
    });

    document.querySelectorAll('input[name="metrica"]').forEach(r => {
      r.addEventListener("change", ev => {
        if (!ev.target.checked) return;
        state.metrica = ev.target.value;
        escreverURL();
        renderEvolucao(filtrarProdutos());
      });
    });

    const wrap = document.getElementById("filtros-wrap");
    if (wrap && window.matchMedia("(max-width: 1000px)").matches) {
      wrap.open = false;
    }
  }

  async function init() {
    lerURL();
    try {
      const resp = await fetch("catalogo.json");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      state.catalogo = await resp.json();
    } catch (erro) {
      const st = document.getElementById("status-coleta");
      st.className = "status erro";
      st.textContent = "Falha ao carregar dados";
      const err = document.getElementById("erro-global");
      err.textContent = `Não consegui carregar catalogo.json (${erro.message}).`;
      err.hidden = false;
      return;
    }

    renderStatus();
    if (!state.catalogo.produtos.length) {
      const err = document.getElementById("erro-global");
      err.className = "painel info";
      err.textContent = "Banco ainda sem produtos. A primeira coleta diária (8h BRT) preenche o painel.";
      err.hidden = false;
      return;
    }

    renderKPIs();
    renderVisaoGeral();
    renderControlesFiltros();
    document.getElementById("conteudo-filtrado").hidden = false;
    vincularEventos();
    atualizarTudo();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
