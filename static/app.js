/* ============================================================================
   Secretaria de Auditoria | Frontend Controller (Charts, Filters, Heatmaps, X-Ray, AI)
   ============================================================================ */

const state = {
  activeTab: "overview",
  filters: {
    plan: "Todos",
    demandante: "Todos",
    modalidade: "Todos",
    categoria: "Todos",
    status: "Todos",
    cumprimento: "Todos",
    deadline_ym: "Todos",
    risco: "Todos",
    search: "",
    dedupe_sei: true,
  },
  overviewMetric: "count", // 'count' | 'value'
  ltGroup: "modalidade",   // 'modalidade' | 'categoria' | 'demandante'
  stageSort: "score",      // 'score' | 'sequence'
  criticalFilter: "all",   // 'all' | 'risk_critical' | 'overdue_final' | 'stage_delayed' | 'failed'
  criticalIncludeCompleted: false,
  criticalUnitFilter: null, // { field: 'demandante' | 'responsavel_atual', value: string }
  lastCriticalDisplayedRows: [],
  tableSorts: {},          // { [tableId]: Array<{ by, dir, type }> }
  tableSort: { by: "prazo_conclusao", dir: "asc" },
  tablePage: 1,
  tablePageSize: 50,
  docPlan: null,
  docModality: null,
  procPlan: null,
  procModality: null,
  bpmnZoom: 1.0,
  bpmnHighlight: true,
  cache: {
    meta: null,
    overview: null,
    bottlenecks: null,
    failures: null,
    critical: null,
    docs: null,
    sim: null,
    process: null,
    ai: null,
  },
  charts: {},
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* ---------- Formatting Helpers ---------- */
function fmtBRL(v) {
  const num = Number(v || 0);
  return num.toLocaleString("pt-BR", { style: "currency", currency: "BRL", maximumFractionDigits: 2 });
}

function fmtBRLShort(v) {
  const num = Number(v || 0);
  if (num >= 1e9) return `R$ ${(num / 1e9).toFixed(2).replace(".", ",")} bi`;
  if (num >= 1e6) return `R$ ${(num / 1e6).toFixed(2).replace(".", ",")} mi`;
  if (num >= 1e3) return `R$ ${(num / 1e3).toFixed(1).replace(".", ",")} mil`;
  return fmtBRL(num);
}

function fmtInt(v) {
  return Number(v || 0).toLocaleString("pt-BR");
}

function fmtDateBR(iso) {
  if (!iso) return "-";
  const p = String(iso).split("-");
  if (p.length !== 3) return iso;
  return `${p[2]}/${p[1]}/${p[0]}`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function simpleMarkdownToHtml(md) {
  if (!md) return "";
  let html = escapeHtml(md);
  html = html.replace(/^###\s+(.+)$/gm, "<h3>$1</h3>");
  html = html.replace(/^##\s+(.+)$/gm, "<h3>$1</h3>");
  html = html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\*(.+?)\*/g, "<em>$1</em>");
  html = html.replace(/^\d+\.\s+(.+)$/gm, "<li>$1</li>");
  html = html.replace(/^-\s+(.+)$/gm, "<li>$1</li>");
  html = html.replace(/(<li>.*<\/li>\n?)+/g, (m) => `<ul>${m}</ul>`);
  html = html.replace(/\n{2,}/g, "<br><br>").replace(/\n/g, "<br>");
  return html;
}

function setLoading(show) {
  $("#globalLoader").classList.toggle("show", show);
}

function buildQueryParams(extra = {}) {
  const params = new URLSearchParams();
  const merged = { ...state.filters, ...extra };
  for (const [k, v] of Object.entries(merged)) {
    if (k === "dedupe_sei") {
      params.set(k, v ? "true" : "false");
    } else if (v !== null && v !== undefined && v !== "" && v !== "Todos") {
      params.set(k, v);
    }
  }
  return params.toString();
}

async function apiGet(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`Erro HTTP ${res.status}`);
  return res.json();
}

async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Erro HTTP ${res.status}`);
  return res.json();
}

/* ---------- Generic Table Sorting Helpers (3-state + Shift+Click Multi-Sort) ---------- */
function updateSortHeaderIcons(tableId, criteriaList, attrName = "scol") {
  const list = Array.isArray(criteriaList) ? criteriaList : (criteriaList ? [{ by: criteriaList, dir: arguments[2] }] : []);
  $$(`#${tableId} thead th.sortable`).forEach((th) => {
    const baseLabel = th.dataset.label || th.textContent.replace(/\s*[▲▼]\d*$/, "").trim();
    th.dataset.label = baseLabel;
    const idx = list.findIndex((c) => c.by === th.dataset[attrName]);
    if (idx !== -1) {
      const arrow = list[idx].dir === "asc" ? "▲" : "▼";
      const orderNum = list.length > 1 ? String(idx + 1) : "";
      th.textContent = `${baseLabel} ${arrow}${orderNum}`;
    } else {
      th.textContent = baseLabel;
    }
  });
}

function sortTableRows(tableId, rows) {
  const criteria = state.tableSorts[tableId] || [];
  updateSortHeaderIcons(tableId, criteria, "scol");
  if (!criteria.length) return rows;

  const riskRank = { "Crítico": 0, "Atenção": 1, "Controlado": 2, "Alto": 1, "Moderado": 2, "Pequeno": 3, "Não classificado": 4 };

  return [...rows].sort((a, b) => {
    for (const c of criteria) {
      const col = c.by;
      const mult = c.dir === "desc" ? -1 : 1;
      let cmp = 0;
      if (c.type === "risk") {
        const ra = riskRank[a[col]] ?? 9;
        const rb = riskRank[b[col]] ?? 9;
        cmp = ra - rb;
      } else if (c.type === "num") {
        cmp = (Number(a[col]) || 0) - (Number(b[col]) || 0);
      } else {
        const va = String(a[col] ?? "").toLowerCase();
        const vb = String(b[col] ?? "").toLowerCase();
        cmp = va.localeCompare(vb, "pt-BR");
      }
      if (cmp !== 0) return cmp * mult;
    }
    return 0;
  });
}

function bindGenericTableSort(tableId, renderFn) {
  $$(`#${tableId} thead th.sortable`).forEach((th) => {
    th.addEventListener("click", (e) => {
      const col = th.dataset.scol;
      const type = th.dataset.stype || "str";
      let list = [...(state.tableSorts[tableId] || [])];
      const idx = list.findIndex((c) => c.by === col);

      if (e.shiftKey) {
        if (idx !== -1) {
          if (list[idx].dir === "asc") list[idx] = { ...list[idx], dir: "desc" };
          else list.splice(idx, 1);
        } else {
          list.push({ by: col, dir: type === "num" ? "desc" : "asc", type });
        }
      } else {
        if (idx !== -1 && list.length === 1) {
          const curDir = list[0].dir;
          const firstDir = type === "num" ? "desc" : "asc";
          const secondDir = firstDir === "asc" ? "desc" : "asc";
          if (curDir === firstDir) list = [{ by: col, dir: secondDir, type }];
          else list = []; // 3º clique remove a ordenação e volta ao padrão
        } else {
          list = [{ by: col, dir: type === "num" ? "desc" : "asc", type }];
        }
      }
      state.tableSorts[tableId] = list;
      renderFn();
    });
  });
}

/* ---------- Chart Helpers ---------- */
function renderChart(id, config) {
  const canvas = document.getElementById(id);
  if (!canvas) return;
  if (state.charts[id]) {
    state.charts[id].destroy();
  }
  state.charts[id] = new Chart(canvas.getContext("2d"), config);
}

/* ---------- Filters & Meta (Correlacionados + Ordem Temporal / Grau) ---------- */
let _metaReqSeq = 0;

function populateSelect(id, options, currentValue, includeAll = true) {
  const el = document.getElementById(id);
  const rawOpts = options || [];
  const cleanOpts = rawOpts.filter((x) => x !== "Todos");
  const hasAll = includeAll || rawOpts.includes("Todos");
  const opts = includeAll ? ["Todos", ...cleanOpts] : (rawOpts.length ? rawOpts : ["Todos"]);
  const hasSingleMatch = hasAll && cleanOpts.length === 1 && currentValue === "Todos";
  el.innerHTML = opts
    .map((o) => {
      if (o === "Todos") {
        const lbl = hasSingleMatch ? `Tudo (1: ${cleanOpts[0]})` : "Tudo";
        return `<option value="Todos">${escapeHtml(lbl)}</option>`;
      }
      return `<option value="${escapeHtml(o)}">${escapeHtml(o)}</option>`;
    })
    .join("");
  el.value = opts.includes(currentValue) ? currentValue : opts[0];
}

async function loadMeta(preserveFilters = false) {
  const reqId = ++_metaReqSeq;
  const qs = preserveFilters ? buildQueryParams() : "";
  const meta = await apiGet(`/api/meta${qs ? "?" + qs : ""}`);
  if (reqId !== _metaReqSeq) return; // descarta resposta antiga em digitação rápida
  state.cache.meta = meta;

  populateSelect("fPlan", meta.plans, preserveFilters ? state.filters.plan : "Todos", false);
  populateSelect("fDemandante", meta.demandantes, preserveFilters ? state.filters.demandante : "Todos");
  populateSelect("fModalidade", meta.modalidades, preserveFilters ? state.filters.modalidade : "Todos");
  populateSelect("fCategoria", meta.categorias, preserveFilters ? state.filters.categoria : "Todos");
  populateSelect("fStatus", meta.statuses, preserveFilters ? state.filters.status : "Todos");
  populateSelect("fCumprimento", meta.cumprimentos, preserveFilters ? state.filters.cumprimento : "Todos");
  populateSelect("fDeadline", meta.deadlines, preserveFilters ? state.filters.deadline_ym : "Todos");
  populateSelect("fRisco", meta.riscos, preserveFilters ? state.filters.risco : "Todos");

  // Sincronizar state com os valores válidos após correlação
  state.filters.plan = $("#fPlan").value;
  state.filters.demandante = $("#fDemandante").value;
  state.filters.modalidade = $("#fModalidade").value;
  state.filters.categoria = $("#fCategoria").value;
  state.filters.status = $("#fStatus").value;
  state.filters.cumprimento = $("#fCumprimento").value;
  state.filters.deadline_ym = $("#fDeadline").value;
  state.filters.risco = $("#fRisco").value;

  // Sidebar datasets summary (com alerta visual para bases históricas > 90 dias)
  $("#sidebarDatasets").innerHTML = meta.meta.plans
    .map(
      (p) => `
      <div class="dataset-pill" title="Documento: ${escapeHtml(p.source_file)}${p.is_stale ? ` · Base congelada há ${p.days_since_update} dias` : ""}">
        <span>
          <strong>${escapeHtml(p.name)}</strong><button type="button" onclick="promptRenamePlan('${escapeHtml(p.source_file).replace(/'/g, "\\'")}', '${escapeHtml(p.name).replace(/'/g, "\\'")}')" title="Renomear rótulo" style="background:none; border:none; color:#94c5c0; opacity:0.65; cursor:pointer; font-size:10.5px; margin-left:4px; padding:0;">✎</button><br>
          <small style="color:${p.is_stale ? "#fcd34d" : "#94c5c0"}">Atual. ${fmtDateBR(p.last_updated)}${p.is_stale ? ` · ⚠ ${p.days_since_update}d` : ""}</small>
        </span>
        <span style="font-weight:700; color:#5eead4">${fmtInt(p.count)}</span>
      </div>`
    )
    .join("");

  // Populate doc & process plan selectors
  const planNames = meta.meta.plans.map((p) => p.name);
  if (!state.docPlan || !planNames.includes(state.docPlan)) {
    state.docPlan = planNames.includes("PCA 2026") ? "PCA 2026" : planNames[0];
  }
  if (!state.procPlan || !planNames.includes(state.procPlan)) {
    state.procPlan = state.docPlan;
  }
  const planOptionsHtml = planNames
    .map((p) => `<option value="${escapeHtml(p)}">Catálogo: ${escapeHtml(p)}</option>`)
    .join("");
  $("#docPlanSelect").innerHTML = planOptionsHtml;
  $("#docPlanSelect").value = state.docPlan;
  $("#procPlanSelect").innerHTML = planOptionsHtml;
  $("#procPlanSelect").value = state.procPlan;
}

function renderActiveFilterChips() {
  const labels = {
    plan: "Plano",
    demandante: "Demandante",
    modalidade: "Modalidade",
    categoria: "Categoria",
    status: "Status",
    cumprimento: "Prazo",
    deadline_ym: "Conclusão",
    risco: "Risco",
    search: "Busca",
  };
  const chips = [];
  for (const [k, v] of Object.entries(state.filters)) {
    if (k === "dedupe_sei") continue;
    if (v && v !== "Todos") {
      chips.push(`
        <span class="filter-chip">
          ${labels[k]}: ${escapeHtml(v)}
          <button onclick="clearSingleFilter('${k}')" title="Remover filtro">×</button>
        </span>
      `);
    }
  }
  $("#activeFilterChips").innerHTML = chips.join("");
}

let _renameTarget = { sourceFile: "", currentLabel: "" };

window.promptRenamePlan = function (sourceFile, currentLabel) {
  _renameTarget = { sourceFile, currentLabel };
  $("#renameSourceFileText").textContent = sourceFile;
  $("#renameLabelInput").value = currentLabel;
  $("#renameStatusMsg").innerHTML = "";
  $("#btnConfirmRename").disabled = false;
  $("#renameModalBackdrop").classList.add("open");
  setTimeout(() => {
    const inp = $("#renameLabelInput");
    inp.focus();
    inp.select();
  }, 40);
};

async function submitRenamePlan() {
  const next = ($("#renameLabelInput").value || "").trim();
  if (!next) {
    $("#renameStatusMsg").innerHTML = `<span style="color:#dc2626">Informe um rótulo válido.</span>`;
    return;
  }
  if (next === _renameTarget.currentLabel) {
    $("#renameModalBackdrop").classList.remove("open");
    return;
  }
  $("#btnConfirmRename").disabled = true;
  $("#renameStatusMsg").innerHTML = `<span style="color:#0f766e">Salvando novo rótulo...</span>`;
  try {
    const res = await apiPost("/api/plans/rename", { source_file: _renameTarget.sourceFile, new_label: next });
    if (state.filters.plan === _renameTarget.currentLabel) {
      state.filters.plan = res.plan || next;
    }
    $("#renameModalBackdrop").classList.remove("open");
    await loadMeta(true);
    await refreshAllViews();
  } catch (err) {
    $("#renameStatusMsg").innerHTML = `<span style="color:#dc2626">${escapeHtml(err.message)}</span>`;
    $("#btnConfirmRename").disabled = false;
  }
}

window.clearSingleFilter = async function (key) {
  state.filters[key] = key === "search" ? "" : "Todos";
  const mapEl = {
    plan: "#fPlan",
    demandante: "#fDemandante",
    modalidade: "#fModalidade",
    categoria: "#fCategoria",
    status: "#fStatus",
    cumprimento: "#fCumprimento",
    deadline_ym: "#fDeadline",
    risco: "#fRisco",
    search: "#fSearch",
  };
  if (mapEl[key]) $(mapEl[key]).value = state.filters[key];
  state.tablePage = 1;
  await loadMeta(true);
  await refreshAllViews();
};

window.quickFilter = async function (key, val) {
  state.filters[key] = state.filters[key] === val ? "Todos" : val;
  const mapEl = { demandante: "#fDemandante", modalidade: "#fModalidade", categoria: "#fCategoria" };
  if (mapEl[key]) $(mapEl[key]).value = state.filters[key];
  state.tablePage = 1;
  await loadMeta(true);
  await refreshAllViews();
};

/* ---------- Master Refresh ---------- */
async function refreshAllViews() {
  setLoading(true);
  renderActiveFilterChips();
  try {
    const qs = buildQueryParams();
    // Always fetch overview for badges + header count
    const critQs = buildQueryParams({ include_completed: state.criticalIncludeCompleted ? "true" : "false" });
    const [ov, fl, cr] = await Promise.all([
      apiGet(`/api/overview?${qs}`),
      apiGet(`/api/failures?${qs}`),
      apiGet(`/api/critical-processes?${critQs}`),
    ]);
    state.cache.overview = ov;
    state.cache.failures = fl;
    state.cache.critical = cr;

    $("#badgeCount").textContent = fmtInt(ov.kpis.total_contracts);
    $("#badgeFail").textContent = fmtInt(fl.summary.unsuccessful_total);
    $("#badgeCritical").textContent = fmtInt(cr.summary.total_critical);
    const dedupeNote = ov.kpis.dedupe_removed_count > 0
      ? ` (${fmtInt(ov.kpis.dedupe_removed_count)} dupl. SEI consolidadas)`
      : "";
    $("#headerScopeInfo").textContent =
      `${fmtInt(ov.kpis.total_contracts)} contratações filtradas${dedupeNote} | Valor estimado: ${fmtBRL(ov.kpis.total_value)}`;

    renderOverview(ov);
    renderFailures(fl);
    renderCriticalProcesses(cr);

    if (state.activeTab === "details") {
      await loadContractsTable();
    } else if (state.activeTab === "bottlenecks") {
      await loadBottlenecks();
    } else if (state.activeTab === "process") {
      await loadProcessMap();
    } else if (state.activeTab === "docs") {
      await loadDocumentation();
    } else if (state.activeTab === "ai") {
      await loadAIDiagnosis(false);
    }
  } catch (err) {
    console.error(err);
  } finally {
    setLoading(false);
  }
}

/* ============================================================================
   TAB 1: SÍNTESE EXECUTIVA
   ============================================================================ */
function renderOverview(ov) {
  const k = ov.kpis;
  const staleBanner = k.stale_active_count > 0
    ? `<div style="grid-column:1/-1; background:#fffbeb; border:1px solid #f59e0b; color:#92400e; padding:8px 12px; border-radius:8px; font-size:12px; display:flex; align-items:center; justify-content:space-between; gap:10px;">
         <span>⚠ <strong>Base histórica congelada (&gt;90 dias):</strong> ${fmtInt(k.stale_active_count)} processo(s) ainda marcado(s) como ativo(s) em <strong>${escapeHtml((k.stale_plans_in_scope || []).join(", "))}</strong> entram nos totais e filas.</span>
       </div>`
    : "";
  const valNote = k.fallback_total_value_count > 0
    ? ` <span title="${k.fallback_total_value_count} processo(s) com valor anual zerado somados pelo Valor Total" style="color:#b45309;">(${k.fallback_total_value_count} via total)</span>`
    : "";
  const overdueSub = k.on_time_but_overdue_final_count > 0
    ? ` · <strong>${fmtInt(k.overdue_final_count)}</strong> prazo final vencido (${fmtInt(k.on_time_but_overdue_final_count)} "Em dia" na etapa)`
    : ` · <strong>${fmtInt(k.overdue_final_count)}</strong> prazo final vencido`;

  $("#overviewKpis").innerHTML = `
    ${staleBanner}
    <div class="kpi-card hero">
      <div class="kpi-label">Total de Contratações</div>
      <div class="kpi-value">${fmtInt(k.total_contracts)}</div>
      <div class="kpi-sub">Valor: <strong>${fmtBRLShort(k.total_value)}</strong>${valNote}</div>
    </div>
    <div class="kpi-card accent-danger">
      <div class="kpi-label">Etapa Atrasada / Prazo Vencido</div>
      <div class="kpi-value" style="color:var(--danger-bar)">${k.delayed_pct}%</div>
      <div class="kpi-sub">${fmtInt(k.delayed_count)} etapa atrasada${overdueSub}</div>
    </div>
    <div class="kpi-card accent-ok">
      <div class="kpi-label">Concluídas</div>
      <div class="kpi-value" style="color:var(--ok-text)">${k.completed_pct}%</div>
      <div class="kpi-sub">${fmtInt(k.completed_count)} finalizadas · ${fmtInt(k.on_time_active_count)} em dia</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Mal Sucedidas / Suspensas</div>
      <div class="kpi-value" style="color:var(--warn-text)">${fmtInt(k.at_risk_total)}</div>
      <div class="kpi-sub">${fmtInt(k.failed_count)} interr./frustr. · ${fmtInt(k.suspended_count)} suspensas</div>
    </div>
    <div class="kpi-card accent-blue">
      <div class="kpi-label">Tempo Médio Contratação</div>
      <div class="kpi-value">${k.avg_lead_time_completed_days ? k.avg_lead_time_completed_days + " d" : "N/D"}</div>
      <div class="kpi-sub">Mediana: ${k.median_lead_time_completed_days ? k.median_lead_time_completed_days + " dias corridos" : "N/D"}</div>
    </div>
    <div class="kpi-card accent-teal">
      <div class="kpi-label">Atraso nas Etapas</div>
      <div class="kpi-value">${k.delivery_delay_rate_pct}%</div>
      <div class="kpi-sub">Média ${k.avg_stage_delay_bdays} d.u. · Base: ${escapeHtml(k.deliveries_scope || "Fluxo padrão")}</div>
    </div>
  `;

  // Fluxo Donut
  renderChart("chartFluxo", {
    type: "doughnut",
    data: {
      labels: ov.fluxo_dist.map((x) => `${x.name} (${x.pct}%)`),
      datasets: [{
        data: ov.fluxo_dist.map((x) => x.count),
        backgroundColor: ["#163840", "#14b8a6", "#64748b"],
        borderWidth: 2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "62%",
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 11, font: { size: 11 } } },
      },
    },
  });

  // Status horizontal bars
  renderChart("chartStatus", {
    type: "bar",
    data: {
      labels: ov.status_dist.map((x) => x.name),
      datasets: [{
        label: "Contratações",
        data: ov.status_dist.map((x) => x.count),
        backgroundColor: ov.status_dist.map((x) => {
          if (x.name === "Concluída") return "#0f766e";
          if (x.name === "Em andamento") return "#163840";
          if (x.name === "Interrompida" || x.name === "Frustrada") return "#dc2626";
          if (x.name === "Suspensa") return "#f59e0b";
          return "#94a3b8";
        }),
        borderRadius: 4,
      }],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const row = ov.status_dist[ctx.dataIndex];
              return ` ${row.count} (${row.pct}%) · ${fmtBRLShort(row.value)}`;
            },
          },
        },
      },
      scales: { x: { grid: { color: "#f1f5f9" } }, y: { grid: { display: false } } },
    },
  });

  // Cumprimento do Prazo
  renderChart("chartCumprimento", {
    type: "bar",
    data: {
      labels: ov.cumprimento_dist.map((x) => x.name),
      datasets: [{
        label: "Contratações",
        data: ov.cumprimento_dist.map((x) => x.count),
        backgroundColor: ov.cumprimento_dist.map((x) => {
          if (x.name === "Atrasada") return "#dc2626";
          if (x.name === "Finalizada") return "#0f766e";
          if (x.name === "Em dia") return "#0284c7";
          if (x.name === "Interrompida" || x.name === "Frustrada") return "#475569";
          return "#94a3b8";
        }),
        borderRadius: 4,
      }],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const row = ov.cumprimento_dist[ctx.dataIndex];
              return ` ${row.count} (${row.pct}%) · ${fmtBRLShort(row.value)}`;
            },
          },
        },
      },
      scales: { x: { grid: { color: "#f1f5f9" } }, y: { grid: { display: false } } },
    },
  });

  // Timeline contínua com marcação de "Hoje"
  renderChart("chartTimeline", {
    type: "bar",
    data: {
      labels: ov.timeline.map((x) => x.label),
      datasets: [
        {
          label: "Concluídas",
          data: ov.timeline.map((x) => x.completed),
          backgroundColor: "#0f766e",
          borderRadius: 3,
        },
        {
          label: "Atrasadas",
          data: ov.timeline.map((x) => x.delayed),
          backgroundColor: "#dc2626",
          borderRadius: 3,
        },
        {
          label: "Outras (Em dia / Interr. / Susp.)",
          data: ov.timeline.map((x) => Math.max(0, x.count - x.completed - x.delayed)),
          backgroundColor: "#94a3b8",
          borderRadius: 3,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "top", labels: { boxWidth: 12 } } },
      scales: {
        x: {
          stacked: true,
          grid: { display: false },
          ticks: {
            color: (ctx) => (ov.timeline[ctx.index] && ov.timeline[ctx.index].is_today ? "#0f766e" : "#64748b"),
            font: (ctx) => ({
              size: 11,
              weight: ov.timeline[ctx.index] && ov.timeline[ctx.index].is_today ? "bold" : "normal",
            }),
          },
        },
        y: { stacked: true, grid: { color: "#f1f5f9" } },
      },
    },
  });

  renderRankings(ov);
}

window.setOverviewMetric = function (metric) {
  state.overviewMetric = metric;
  $$("#metricToggle button").forEach((b) => {
    b.classList.toggle("active", b.dataset.metric === metric);
  });
  if (state.cache.overview) renderRankings(state.cache.overview);
};

function renderRankings(ov) {
  const metric = state.overviewMetric;
  const renderList = (containerId, rows, filterKey) => {
    const sorted = [...rows].sort((a, b) => (b[metric] || 0) - (a[metric] || 0));
    const maxVal = sorted.length ? Math.max(...sorted.map((r) => r[metric] || 0), 1) : 1;
    document.getElementById(containerId).innerHTML = sorted
      .map((r) => {
        const w = Math.max(3, Math.round(((r[metric] || 0) / maxVal) * 100));
        const valText = metric === "count" ? `${fmtInt(r.count)}` : fmtBRLShort(r.value);
        const isSelected = state.filters[filterKey] === r.name;
        return `
          <div class="ranking-item" style="${isSelected ? "background:#ccfbf1; outline:1px solid #0f766e;" : ""}"
               onclick="quickFilter('${filterKey}', '${escapeHtml(r.name).replace(/'/g, "\\'")}')">
            <div class="ranking-top">
              <span class="ranking-name" title="${escapeHtml(r.name)}">${escapeHtml(r.name)}</span>
              <span class="ranking-val">${valText}</span>
            </div>
            <div class="ranking-bar-bg">
              <div class="ranking-bar-fill" style="width:${w}%"></div>
            </div>
            <div class="ranking-meta">
              <span>Atrasadas: <strong style="color:${r.delayed_pct >= 40 ? "#dc2626" : "#475569"}">${r.delayed_count} (${r.delayed_pct}%)</strong></span>
              <span>Insucessos: ${r.failed_count} · ${r.avg_lead_time_days ? r.avg_lead_time_days + "d méd." : "-"}</span>
            </div>
          </div>
        `;
      })
      .join("") || "<p style='color:#64748b'>Sem registros.</p>";
  };

  renderList("rankCategoria", ov.by_categoria, "categoria");
  renderList("rankModalidade", ov.by_modalidade, "modalidade");
  renderList("rankDemandante", ov.by_demandante, "demandante");
}

/* ============================================================================
   TAB 2: DETALHES DAS CONTRATAÇÕES + RAIO-X DRAWER
   ============================================================================ */
async function loadContractsTable() {
  const qs = buildQueryParams({
    sort_by: state.tableSort.by,
    sort_dir: state.tableSort.dir,
    page: state.tablePage,
    page_size: state.tablePageSize,
  });
  const data = await apiGet(`/api/contracts?${qs}`);
  updateSortHeaderIcons("contractsTable", [{ by: state.tableSort.by, dir: state.tableSort.dir }], "sort");

  const rowClass = (cump) => {
    const l = (cump || "").toLowerCase();
    if (l.includes("atras")) return "row-atrasada";
    if (l.includes("finaliz")) return "row-finalizada";
    if (l.includes("em dia")) return "row-em-dia";
    if (l.includes("interromp") || l.includes("frustra")) return "row-interrompida";
    return "row-na";
  };

  $("#contractsTbody").innerHTML = data.items
    .map(
      (c) => `
      <tr class="clickable-row ${rowClass(c.cumprimento)}" onclick="openContractDrawer('${escapeHtml(c.uid)}')">
        <td><span class="badge badge-teal">${escapeHtml(c.plan)}</span></td>
        <td><strong>${escapeHtml(c.demandante)}</strong></td>
        <td style="white-space:nowrap; font-family:monospace; font-size:12px;">${escapeHtml(c.sei)}</td>
        <td>${escapeHtml(c.categoria)}</td>
        <td>${escapeHtml(c.modalidade)}</td>
        <td style="max-width:340px; white-space:normal; line-height:1.35;">${escapeHtml(c.objeto || c.titulo)}</td>
        <td style="text-align:right; white-space:nowrap; font-weight:600;">${
          c.valor_efetivo
            ? fmtBRL(c.valor_efetivo) + (c.valor_fonte === "total" ? ' <span title="Valor anual zerado; exibindo Valor Total Estimado" style="font-size:10px; color:#b45309; font-weight:700;">(total)</span>' : "")
            : "-"
        }</td>
        <td style="white-space:nowrap;">${fmtDateBR(c.prazo_conclusao)}${
          c.prazo_vencido
            ? `<br><span style="font-size:10px; color:#dc2626; font-weight:700;">Vencido ${fmtInt(c.dias_prazo_vencido)}d</span>`
            : ""
        }</td>
        <td style="max-width:200px;">${escapeHtml(c.proxima_entrega)}</td>
        <td><strong>${escapeHtml(c.responsavel_atual)}</strong></td>
        <td>
          <div class="prog-wrap">
            <div class="prog-track"><div class="prog-fill" style="width:${Math.min(100, c.evolucao || 0)}%"></div></div>
            <span style="font-size:11px; font-weight:700;">${c.evolucao}%</span>
          </div>
        </td>
        <td><span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span></td>
      </tr>
    `
    )
    .join("") || `<tr><td colspan="12" style="text-align:center; padding:24px;">Nenhuma contratação encontrada para os filtros selecionados.</td></tr>`;

  const totalPages = Math.max(1, Math.ceil(data.total / state.tablePageSize));
  $("#contractsPagination").innerHTML = `
    <span>Exibindo <strong>${data.items.length}</strong> de <strong>${fmtInt(data.total)}</strong> contratações (Página ${data.page} de ${totalPages})</span>
    <div style="display:flex; gap:6px;">
      <button class="btn" ${data.page <= 1 ? "disabled" : ""} onclick="changeTablePage(${data.page - 1})">← Anterior</button>
      <button class="btn" ${data.page >= totalPages ? "disabled" : ""} onclick="changeTablePage(${data.page + 1})">Próxima →</button>
    </div>
  `;
}

window.changeTablePage = async function (p) {
  state.tablePage = p;
  setLoading(true);
  await loadContractsTable();
  setLoading(false);
};

function statusBadgeClass(st) {
  if (st === "Concluída") return "badge-ok";
  if (st === "Em andamento") return "badge-blue";
  if (st === "Interrompida" || st === "Frustrada" || st === "Deserta") return "badge-danger";
  if (st === "Suspensa") return "badge-warn";
  return "badge-muted";
}

window.openContractDrawer = async function (uid) {
  setLoading(true);
  try {
    const c = await apiGet(`/api/contracts/${encodeURIComponent(uid)}`);
    const delRows = (c.deliveries || [])
      .map((d) => {
        let stBadge = `<span class="badge badge-muted">Pendente</span>`;
        if (d.status === "on_time") stBadge = `<span class="badge badge-ok">SLA: Em dia (+${d.compliance_days ?? 0} d.u.)</span>`;
        else if (d.status === "delayed") stBadge = `<span class="badge badge-danger">SLA: Atraso (${d.compliance_days} d.u.)</span>`;
        else if (d.status === "pending_overdue") stBadge = `<span class="badge badge-danger">SLA: Pendente atrasada (${d.compliance_days} d.u.)</span>`;

        let schedNote = "";
        if (d.planned_date && d.actual_date) {
          const dtPlan = new Date(d.planned_date + "T00:00:00");
          const dtReal = new Date(d.actual_date + "T00:00:00");
          const diffCal = Math.round((dtReal - dtPlan) / 86400000);
          if (diffCal > 0) {
            schedNote = `<br><small style="color:#b91c1c; font-weight:600;">Cronog.: +${diffCal}d após planejada</small>`;
          } else if (diffCal < 0) {
            schedNote = `<br><small style="color:#0f766e;">Cronog.: ${Math.abs(diffCal)}d antes da planejada</small>`;
          } else {
            schedNote = `<br><small style="color:#0f766e;">Cronog.: na data planejada</small>`;
          }
        }
        return `
          <tr>
            <td><strong>${escapeHtml(d.code)}</strong></td>
            <td>${escapeHtml(d.artifact)}<br><small style="color:#64748b">${escapeHtml(d.macro_phase)}</small></td>
            <td>${escapeHtml(d.responsible)}</td>
            <td style="white-space:nowrap">${fmtDateBR(d.planned_date)}</td>
            <td style="white-space:nowrap">${fmtDateBR(d.actual_date)}</td>
            <td>${stBadge}${schedNote}</td>
          </tr>
        `;
      })
      .join("");

    const valEfetivo = c.valor_anual || c.valor_total || 0;
    const valLabel = c.valor_anual ? fmtBRL(c.valor_anual) : (c.valor_total ? `${fmtBRL(c.valor_total)} (total)` : "Não informado");

    $("#detailDrawerContent").innerHTML = `
      <div class="drawer-header">
        <div>
          <div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:6px;">
            <span class="badge badge-teal">${escapeHtml(c.plan)}</span>
            <span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span>
            <span class="badge ${c.cumprimento === "Atrasada" ? "badge-danger" : "badge-muted"}">${escapeHtml(c.cumprimento)}</span>
            <span class="badge badge-warn">Risco: ${escapeHtml(c.nivel_risco)}</span>
          </div>
          <h2 style="font-size:16px; color:var(--sidebar-bg); line-height:1.35;">${escapeHtml(c.objeto || c.titulo)}</h2>
          <div style="font-size:12px; color:var(--text-muted); margin-top:3px;">
            SEI: <strong>${escapeHtml(c.sei)}</strong> · Código: ${escapeHtml(c.code)} · ${escapeHtml(c.demandante_full)}
          </div>
          <div style="margin-top:8px;">
            <button type="button" class="btn btn-primary" style="padding:5px 10px; font-size:11.5px;" onclick="openProcessInBpmn('${escapeHtml(c.sei).replace(/'/g, "\\'")}')">🗺 Ver este processo no Mapeamento BPMN</button>
          </div>
        </div>
        <button class="drawer-close" onclick="closeContractDrawer()">×</button>
      </div>

      <div class="detail-meta-grid">
        <div class="detail-meta-box"><small>${c.valor_anual ? "Valor Anual Estimado" : "Valor Estimado"}</small><strong>${valLabel}</strong></div>
        <div class="detail-meta-box"><small>Modalidade</small><strong>${escapeHtml(c.modalidade)}</strong></div>
        <div class="detail-meta-box"><small>Categoria</small><strong>${escapeHtml(c.categoria)}</strong></div>
        <div class="detail-meta-box"><small>Prazo Conclusão</small><strong>${fmtDateBR(c.prazo_conclusao)}</strong></div>
        <div class="detail-meta-box"><small>Progresso</small><strong>${c.evolucao}% (${c.deliveries_done}/${c.deliveries_total} etapas)</strong></div>
        <div class="detail-meta-box"><small>Tempo Real Medido</small><strong>${c.lead_time_days ? c.lead_time_days + " dias corridos" : "Em apuração"}</strong></div>
      </div>

      <div style="margin-bottom:14px;">
        <div class="card-title" style="font-size:13px; margin-bottom:4px;">Descrição Completa do Objeto</div>
        <p style="font-size:12.5px; color:var(--text-secondary); background:#f8fafc; padding:10px; border-radius:8px; border:1px solid var(--border-color);">${escapeHtml(c.objeto)}</p>
      </div>

      ${c.observacoes ? `
        <div class="card-title" style="font-size:13px; margin-bottom:5px;">Histórico de Tramitação / Observações SEI</div>
        <div class="obs-box">${escapeHtml(c.observacoes)}</div>
      ` : ""}

      <div class="card-title" style="font-size:13px; margin-bottom:4px;">Linha do Tempo de Etapas e Documentos (${c.deliveries.length} entregas)</div>
      <div style="font-size:11px; color:#64748b; margin-bottom:8px;">
        <strong>Réguas exibidas:</strong> <em>SLA</em> = cumprimento do prazo padrão da própria etapa (dias úteis); <em>Cronog.</em> = desvio da Data Realizada frente à Data Planejada (dias corridos).
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Cód.</th>
              <th>Artefato / Etapa</th>
              <th>Responsável</th>
              <th>Planejada</th>
              <th>Realizada</th>
              <th>Situação</th>
            </tr>
          </thead>
          <tbody>${delRows || "<tr><td colspan='6' style='text-align:center; padding:16px;'>Sem controle detalhado de etapas (fluxo alternativo ou sem entregas registradas).</td></tr>"}</tbody>
        </table>
      </div>
    `;
    $("#detailDrawerBackdrop").classList.add("open");
  } finally {
    setLoading(false);
  }
};

window.closeContractDrawer = function () {
  $("#detailDrawerBackdrop").classList.remove("open");
};

window.openProcessInBpmn = async function (sei) {
  closeContractDrawer();
  state.filters.search = sei;
  $("#fSearch").value = sei;
  await loadMeta(true);
  document.querySelector('#mainTabs .nav-tab[data-tab="process"]').click();
  await refreshAllViews();
};

/* ============================================================================
   TAB 3: ESTATÍSTICAS DE PRAZOS & GARGALOS
   ============================================================================ */
async function loadBottlenecks() {
  const qs = buildQueryParams();
  const bn = await apiGet(`/api/bottlenecks?${qs}`);
  state.cache.bottlenecks = bn;
  const ov = state.cache.overview;
  const k = ov ? ov.kpis : {};

  $("#bottleneckKpis").innerHTML = `
    <div class="kpi-card hero">
      <div class="kpi-label">Fluxo Padrão Analisado</div>
      <div class="kpi-value">${fmtInt(bn.standard_flow_count)}</div>
      <div class="kpi-sub">Processos com rastreamento por etapa</div>
    </div>
    <div class="kpi-card accent-ok">
      <div class="kpi-label">Entregas Em Dia</div>
      <div class="kpi-value" style="color:var(--ok-text)">${fmtInt(k.deliveries_on_time)}</div>
      <div class="kpi-sub">Concluídas dentro do SLA (Fluxo padrão)</div>
    </div>
    <div class="kpi-card accent-danger">
      <div class="kpi-label">Entregas Com Atraso</div>
      <div class="kpi-value" style="color:var(--danger-bar)">${fmtInt(k.deliveries_delayed)}</div>
      <div class="kpi-sub">Taxa: <strong>${k.delivery_delay_rate_pct}%</strong> · Média ${k.avg_stage_delay_bdays} d.u.</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Entregas A Fazer</div>
      <div class="kpi-value">${fmtInt(k.deliveries_pending)}</div>
      <div class="kpi-sub">${fmtInt(bn.active_wip_count)} processos ativos em fila</div>
    </div>
  `;

  // Top 10 Gargalos (eixos X separados: inferior = Qtd. entregas, superior = Atraso médio em d.u.)
  const top10 = bn.top_bottlenecks.slice(0, 10);
  renderChart("chartTopBottlenecks", {
    type: "bar",
    data: {
      labels: top10.map((x) => {
        const clean = x.artifact.replace(/\s*\([^)]*\)/g, "").trim();
        return clean.length > 28 ? clean.slice(0, 27) + "…" : clean;
      }),
      datasets: [
        {
          label: "Entregas com Atraso (qtd.)",
          data: top10.map((x) => x.delayed),
          backgroundColor: "#dc2626",
          borderRadius: 4,
          xAxisID: "x",
        },
        {
          label: "Atraso Médio (dias úteis)",
          data: top10.map((x) => x.avg_delay_days),
          backgroundColor: "#f59e0b",
          borderRadius: 4,
          xAxisID: "x1",
        },
      ],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      layout: { padding: { left: 4, right: 10 } },
      plugins: {
        legend: { position: "top" },
        tooltip: {
          callbacks: {
            title: (items) => {
              const s = top10[items[0].dataIndex];
              return `${s.artifact} (${s.responsible})`;
            },
            afterBody: (items) => {
              const s = top10[items[0].dataIndex];
              return `Taxa de atraso: ${s.delay_rate_pct}% | Mediana: ${s.median_delay_days} d.u. | P90: ${s.p90_delay_days} d.u. | Índice: ${s.bottleneck_score}`;
            },
          },
        },
      },
      scales: {
        x: {
          position: "bottom",
          title: { display: true, text: "Qtd. entregas atrasadas", color: "#dc2626", font: { size: 11, weight: "bold" } },
          grid: { color: "#f1f5f9" },
        },
        x1: {
          position: "top",
          title: { display: true, text: "Atraso médio (dias úteis)", color: "#b45309", font: { size: 11, weight: "bold" } },
          grid: { drawOnChartArea: false },
        },
        y: { grid: { display: false }, ticks: { font: { size: 11 }, autoSkip: false } },
      },
    },
  });

  // Gargalos por Macro-Fase
  renderChart("chartPhaseBottlenecks", {
    type: "bar",
    data: {
      labels: bn.by_phase.map((p) => p.phase),
      datasets: [
        { label: "Em dia", data: bn.by_phase.map((p) => p.on_time), backgroundColor: "#10b981", borderRadius: 4 },
        { label: "Com atraso", data: bn.by_phase.map((p) => p.delayed), backgroundColor: "#ef4444", borderRadius: 4 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { position: "top" },
        tooltip: {
          callbacks: {
            afterBody: (items) => {
              const p = bn.by_phase[items[0].dataIndex];
              return `Taxa atraso: ${p.delay_rate_pct}% | Atraso médio: ${p.avg_delay_days} d.u.`;
            },
          },
        },
      },
      scales: { x: { stacked: true, grid: { display: false } }, y: { stacked: true, grid: { color: "#f1f5f9" } } },
    },
  });

  renderLeadTimeChart(bn);

  renderWipTable(bn);
  renderRespMatrix(bn);
  renderStageMatrix(bn);
}

function renderWipTable(bn) {
  const wipRows = sortTableRows("wipTable", bn.current_wip || []);
  $("#wipTbody").innerHTML = wipRows
    .map(
      (w) => `
      <tr>
        <td><strong>${escapeHtml(w.stage)}</strong></td>
        <td>${escapeHtml(w.responsible)}</td>
        <td style="text-align:right; font-weight:700;">${fmtInt(w.count)}</td>
        <td style="text-align:right;"><span class="badge ${w.delayed_count > 0 ? "badge-danger" : "badge-ok"}">${fmtInt(w.delayed_count)}</span></td>
        <td style="text-align:right; white-space:nowrap;">${fmtBRLShort(w.value)}</td>
      </tr>
    `
    )
    .join("") || "<tr><td colspan='5' style='text-align:center; padding:16px;'>Sem processos ativos pendentes.</td></tr>";
}

function renderRespMatrix(bn) {
  const respRows = sortTableRows("respMatrixTable", bn.by_responsible || []);
  const maxOnR = Math.max(...respRows.map((r) => r.on_time), 1);
  const maxDelR = Math.max(...respRows.map((r) => r.delayed), 1);
  const maxPenR = Math.max(...respRows.map((r) => r.pending), 1);

  $("#respMatrixTbody").innerHTML = respRows
    .map((r) => {
      const gAlpha = (0.1 + 0.55 * (r.on_time / maxOnR)).toFixed(2);
      const rAlpha = (0.08 + 0.6 * (r.delayed / maxDelR)).toFixed(2);
      const pAlpha = (0.08 + 0.45 * (r.pending / maxPenR)).toFixed(2);
      return `
        <tr>
          <td><strong>${escapeHtml(r.responsible)}</strong></td>
          <td class="heat-cell" style="background:rgba(16,185,129,${gAlpha})">${fmtInt(r.on_time)}</td>
          <td class="heat-cell" style="background:rgba(239,68,68,${rAlpha})">${fmtInt(r.delayed)}</td>
          <td class="heat-cell" style="background:rgba(100,116,139,${pAlpha})">${fmtInt(r.pending)}</td>
          <td style="text-align:right; font-weight:700; color:${r.delay_rate_pct >= 50 ? "#dc2626" : "#0f172a"}">${r.delay_rate_pct}%</td>
          <td style="text-align:right;">${r.avg_delay_days} d.u.</td>
          <td style="text-align:right;">${r.p90_delay_days} d.u.</td>
        </tr>
      `;
    })
    .join("");
}

function renderLeadTimeChart(bn) {
  const keyMap = {
    modalidade: bn.lead_time_by_modalidade,
    categoria: bn.lead_time_by_categoria,
    demandante: bn.lead_time_by_demandante,
  };
  const rows = (keyMap[state.ltGroup] || []).filter((x) => x.avg_days_completed || x.avg_days_all).slice(0, 12);
  const datasets = [
    {
      label: "Média Real Concluídas (dias corridos)",
      data: rows.map((r) => r.avg_days_completed ?? 0),
      backgroundColor: "#15363f",
      borderRadius: 4,
    },
  ];
  if (state.ltGroup === "modalidade") {
    datasets.push({
      label: "Prazo Normativo Estimado (dias corridos)",
      data: rows.map((r) => r.normative_calendar_est ?? 0),
      backgroundColor: "#14b8a6",
      borderRadius: 4,
    });
  } else {
    datasets.push({
      label: "Mediana Concluídas (dias)",
      data: rows.map((r) => r.median_days_completed ?? 0),
      backgroundColor: "#14b8a6",
      borderRadius: 4,
    });
  }
  renderChart("chartLeadTime", {
    type: "bar",
    data: { labels: rows.map((r) => r.name), datasets },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "top" } },
      scales: { x: { grid: { color: "#f1f5f9" } }, y: { grid: { display: false }, ticks: { font: { size: 11 } } } },
    },
  });
}

function renderStageMatrix(bn) {
  let rows = [...bn.by_stage];
  if (state.tableSorts["stageMatrixTable"] && state.tableSorts["stageMatrixTable"].by) {
    rows = sortTableRows("stageMatrixTable", rows);
  } else {
    updateSortHeaderIcons("stageMatrixTable", null, "asc", "scol");
    if (state.stageSort === "score") {
      rows.sort((a, b) => b.bottleneck_score - a.bottleneck_score || b.delayed - a.delayed);
    } else {
      rows.sort((a, b) => a.id - b.id);
    }
  }
  const maxOn = Math.max(...rows.map((r) => r.on_time), 1);
  const maxDel = Math.max(...rows.map((r) => r.delayed), 1);
  const maxPen = Math.max(...rows.map((r) => r.pending), 1);

  $("#stageMatrixTbody").innerHTML = rows
    .map((s) => {
      const gA = (0.08 + 0.55 * (s.on_time / maxOn)).toFixed(2);
      const rA = (0.06 + 0.62 * (s.delayed / maxDel)).toFixed(2);
      const pA = (0.06 + 0.42 * (s.pending / maxPen)).toFixed(2);
      return `
        <tr>
          <td><strong>${escapeHtml(s.code)}</strong></td>
          <td><strong>${escapeHtml(s.artifact)}</strong></td>
          <td><small>${escapeHtml(s.macro_phase)}</small></td>
          <td>${escapeHtml(s.responsible)}</td>
          <td style="text-align:right">${s.standard_days} d.u.</td>
          <td class="heat-cell" style="background:rgba(16,185,129,${gA})">${fmtInt(s.on_time)}</td>
          <td class="heat-cell" style="background:rgba(239,68,68,${rA})">${fmtInt(s.delayed)}</td>
          <td class="heat-cell" style="background:rgba(100,116,139,${pA})">${fmtInt(s.pending)}</td>
          <td style="text-align:right; font-weight:700; color:${s.delay_rate_pct >= 50 ? "#dc2626" : "#0f172a"}">${s.delay_rate_pct}%</td>
          <td style="text-align:right">${s.avg_delay_days} d.u.</td>
          <td style="text-align:right"><span class="badge ${s.bottleneck_score >= 40 ? "badge-danger" : s.bottleneck_score >= 15 ? "badge-warn" : "badge-muted"}">${s.bottleneck_score}</span></td>
        </tr>
      `;
    })
    .join("");
}

/* ============================================================================
   TAB 4: CONTRATAÇÕES MAL SUCEDIDAS & RISCOS
   ============================================================================ */
function renderFailures(fl) {
  const s = fl.summary;
  $("#failureKpis").innerHTML = `
    <div class="kpi-card accent-danger">
      <div class="kpi-label">Interrompidas / Frustradas</div>
      <div class="kpi-value" style="color:var(--danger-bar)">${fmtInt(s.failed_count)}</div>
      <div class="kpi-sub">Valor: ${fmtBRLShort(s.value_failed)}</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Processos Suspensos</div>
      <div class="kpi-value" style="color:var(--warn-text)">${fmtInt(s.suspended_count)}</div>
      <div class="kpi-sub">Valor: ${fmtBRLShort(s.value_suspended)}</div>
    </div>
    <div class="kpi-card hero">
      <div class="kpi-label">Valor Total Impactado</div>
      <div class="kpi-value">${fmtBRLShort(s.value_unsuccessful_total)}</div>
      <div class="kpi-sub">${s.unsuccessful_pct}% das contratações do recorte</div>
    </div>
    <div class="kpi-card accent-blue">
      <div class="kpi-label">Esforço Desperdiçado</div>
      <div class="kpi-value">${fmtInt(s.wasted_deliveries_total)}</div>
      <div class="kpi-sub">Média de ${s.avg_deliveries_before_stop} etapas feitas antes de parar</div>
    </div>
  `;

  renderChart("chartFailReasons", {
    type: "bar",
    data: {
      labels: fl.by_reason.map((x) => x.reason),
      datasets: [{
        label: "Ocorrências",
        data: fl.by_reason.map((x) => x.count),
        backgroundColor: "#dc2626",
        borderRadius: 4,
      }],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const r = fl.by_reason[ctx.dataIndex];
              return ` ${r.count} casos (${r.pct}%) · ${fmtBRLShort(r.value)}`;
            },
          },
        },
      },
      scales: { x: { grid: { color: "#f1f5f9" } }, y: { grid: { display: false }, ticks: { font: { size: 11 } } } },
    },
  });

  renderChart("chartDeathPhase", {
    type: "bar",
    data: {
      labels: fl.by_death_phase.map((x) => x.phase),
      datasets: [{
        label: "Processos parados nesta fase",
        data: fl.by_death_phase.map((x) => x.count),
        backgroundColor: "#f59e0b",
        borderRadius: 4,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: { x: { grid: { display: false }, ticks: { font: { size: 11 } } }, y: { grid: { color: "#f1f5f9" } } },
    },
  });

  const fillFailTable = (tableId, tbodyId, rows) => {
    const sorted = sortTableRows(tableId, rows || []);
    document.getElementById(tbodyId).innerHTML = sorted
      .map(
        (r) => `
        <tr>
          <td><strong>${escapeHtml(r.name)}</strong></td>
          <td style="text-align:right">${fmtInt(r.total)}</td>
          <td style="text-align:right; color:#dc2626; font-weight:700;">${fmtInt(r.failed)}</td>
          <td style="text-align:right; color:#b45309; font-weight:700;">${fmtInt(r.suspended)}</td>
          <td style="text-align:right"><span class="badge ${r.unsuccessful_rate_pct >= 25 ? "badge-danger" : "badge-warn"}">${r.unsuccessful_rate_pct}%</span></td>
          <td style="text-align:right; white-space:nowrap">${fmtBRLShort(r.value_impacted)}</td>
        </tr>
      `
      )
      .join("") || "<tr><td colspan='6' style='text-align:center; padding:14px;'>Sem ocorrências.</td></tr>";
  };

  fillFailTable("failDemandanteTable", "failDemandanteTbody", fl.by_demandante);
  fillFailTable("failModalidadeTable", "failModalidadeTbody", fl.by_modalidade);

  const failItemsSorted = sortTableRows("failItemsTable", fl.items || []);
  $("#failItemsTbody").innerHTML = failItemsSorted
    .map(
      (c) => `
      <tr class="clickable-row" onclick="openContractDrawer('${escapeHtml(c.uid)}')">
        <td><span class="badge badge-teal">${escapeHtml(c.plan)}</span></td>
        <td><strong>${escapeHtml(c.demandante)}</strong></td>
        <td style="font-family:monospace; font-size:12px; white-space:nowrap;">${escapeHtml(c.sei)}</td>
        <td style="max-width:290px;">${escapeHtml(c.titulo)}</td>
        <td><span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span></td>
        <td><span class="badge badge-muted">${escapeHtml(c.classified_reason)}</span></td>
        <td style="text-align:right">${c.deliveries_done}/${c.deliveries_total}</td>
        <td style="text-align:right; white-space:nowrap; font-weight:700;">${c.valor_anual ? fmtBRL(c.valor_anual) : "-"}</td>
      </tr>
    `
    )
    .join("") || "<tr><td colspan='8' style='text-align:center; padding:18px;'>Nenhuma contratação mal sucedida/suspensa neste recorte.</td></tr>";
}

/* ============================================================================
   TAB 4B: PROCESSOS CRÍTICOS PRIORITÁRIOS (DEDUPLICADOS + ÍNDICE 0-100)
   ============================================================================ */
window.toggleCriticalUnitFilter = function (field, value) {
  if (state.criticalUnitFilter && state.criticalUnitFilter.field === field && state.criticalUnitFilter.value === value) {
    state.criticalUnitFilter = null;
  } else {
    state.criticalUnitFilter = { field, value };
  }
  if (state.cache.critical) renderCriticalProcesses(state.cache.critical);
};

function renderCriticalUnitMatrices(cr) {
  const renderMatrix = (tableId, tbodyId, rows, field) => {
    const sorted = sortTableRows(tableId, rows || []);
    document.getElementById(tbodyId).innerHTML = sorted
      .map((r) => {
        const isActive = state.criticalUnitFilter && state.criticalUnitFilter.field === field && state.criticalUnitFilter.value === r.name;
        return `
          <tr class="clickable-row" style="${isActive ? "background:#ccfbf1; font-weight:700;" : ""}"
              onclick="toggleCriticalUnitFilter('${field}', '${escapeHtml(r.name).replace(/'/g, "\\'")}')">
            <td><strong>${escapeHtml(r.name)}</strong></td>
            <td style="text-align:right; font-weight:700;">${fmtInt(r.count)}</td>
            <td style="text-align:right; color:#dc2626; font-weight:700;">${fmtInt(r.overdue_final_count)}</td>
            <td style="text-align:right;">${r.avg_delay_days} d</td>
            <td style="text-align:right; white-space:nowrap;">${fmtBRLShort(r.value)}</td>
          </tr>
        `;
      })
      .join("") || "<tr><td colspan='5' style='text-align:center; padding:12px;'>Sem registros.</td></tr>";
  };
  renderMatrix("critDemandanteTable", "critDemandanteTbody", cr.by_demandante, "demandante");
  renderMatrix("critRespTable", "critRespTbody", cr.by_responsavel, "responsavel_atual");
}

function renderCriticalProcesses(cr) {
  if (!cr) return;
  const s = cr.summary;
  $("#criticalKpis").innerHTML = `
    <div class="kpi-card hero">
      <div class="kpi-label">Processos Críticos Únicos</div>
      <div class="kpi-value">${fmtInt(s.total_critical)}</div>
      <div class="kpi-sub">Valor: <strong>${fmtBRLShort(s.total_value)}</strong>${s.duplicates_removed ? ` · ${s.duplicates_removed} duplicados SEI unificados` : ""}</div>
    </div>
    <div class="kpi-card accent-danger">
      <div class="kpi-label">Prazo Final Vencido</div>
      <div class="kpi-value" style="color:var(--danger-bar)">${fmtInt(s.overdue_final_count)}</div>
      <div class="kpi-sub">Data de conclusão já expirada</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Etapa Atrasada (no ciclo)</div>
      <div class="kpi-value" style="color:var(--warn-text)">${fmtInt(s.stage_delayed_count)}</div>
      <div class="kpi-sub">Entrega intermediária vencida</div>
    </div>
    <div class="kpi-card accent-blue">
      <div class="kpi-label">Interr. / Frustr. / Deserta / Susp.</div>
      <div class="kpi-value">${fmtInt(s.failed_suspended_count)}</div>
      <div class="kpi-sub">Risco Crítico: ${fmtInt(s.risk_critical_count)} · Índice méd.: <strong>${s.avg_score}</strong></div>
    </div>
  `;

  renderCriticalUnitMatrices(cr);

  // Chip de filtro de unidade selecionada nas matrizes
  const unitChip = $("#criticalUnitChip");
  if (state.criticalUnitFilter) {
    const lbl = state.criticalUnitFilter.field === "demandante" ? "Demandante" : "Responsável";
    unitChip.style.display = "block";
    unitChip.innerHTML = `
      <span class="filter-chip">
        ${lbl}: ${escapeHtml(state.criticalUnitFilter.value)}
        <button onclick="toggleCriticalUnitFilter('${state.criticalUnitFilter.field}', '${escapeHtml(state.criticalUnitFilter.value).replace(/'/g, "\\'")}')">×</button>
      </span>
    `;
  } else {
    unitChip.style.display = "none";
    unitChip.innerHTML = "";
  }

  let rows = [...(cr.items || [])];
  if (state.criticalFilter === "risk_critical") {
    rows = rows.filter((c) => c.nivel_risco === "Crítico");
  } else if (state.criticalFilter === "overdue_final") {
    rows = rows.filter((c) => c.delay_type === "Prazo Final Vencido");
  } else if (state.criticalFilter === "stage_delayed") {
    rows = rows.filter((c) => c.delay_type === "Etapa Atrasada");
  } else if (state.criticalFilter === "failed") {
    rows = rows.filter((c) => ["Interrompida", "Frustrada", "Deserta", "Suspensa"].includes(c.status));
  }

  if (state.criticalUnitFilter) {
    rows = rows.filter((c) => (c[state.criticalUnitFilter.field] || "Não definido") === state.criticalUnitFilter.value);
  }

  rows = sortTableRows("criticalTable", rows);
  state.lastCriticalDisplayedRows = rows;

  $("#criticalTbody").innerHTML = rows
    .map((c) => {
      const rCls = c.nivel_risco === "Crítico" ? "badge-danger" : c.nivel_risco === "Alto" ? "badge-warn" : "badge-muted";
      const scoreCls = c.criticality_score >= 70 ? "badge-danger" : c.criticality_score >= 45 ? "badge-warn" : "badge-teal";
      const dTypeCls = c.delay_type === "Prazo Final Vencido" ? "#dc2626" : c.delay_type === "Etapa Atrasada" ? "#b45309" : "#64748b";
      const objFull = c.objeto || c.titulo || "";
      const objShort = objFull.length > 95 ? objFull.slice(0, 95) + "…" : objFull;
      const obsShort = c.observacoes ? (c.observacoes.length > 140 ? c.observacoes.slice(0, 140) + "…" : c.observacoes) : "-";
      const planText = c.is_multiplan ? c.plans_shared.join(" + ") : c.plan;
      return `
        <tr class="clickable-row" onclick="openContractDrawer('${escapeHtml(c.uid)}')">
          <td style="text-align:center"><span class="badge ${scoreCls}" style="font-size:12px;">${c.criticality_score}</span></td>
          <td><span class="badge badge-teal">${escapeHtml(planText)}</span></td>
          <td><strong>${escapeHtml(c.demandante)}</strong></td>
          <td style="font-family:monospace; font-size:12px; white-space:nowrap;">${escapeHtml(c.sei)}</td>
          <td style="max-width:250px;" title="${escapeHtml(objFull)}"><strong>${escapeHtml(objShort)}</strong><br><small style="color:#64748b">${escapeHtml(c.modalidade)}</small></td>
          <td><span class="badge ${rCls}">${escapeHtml(c.nivel_risco)}</span></td>
          <td style="text-align:right; white-space:nowrap; font-weight:700; color:${dTypeCls};">${c.delay_days > 0 ? fmtInt(c.delay_days) + " d" : "-"}</td>
          <td>
            <span class="badge ${statusBadgeClass(c.status)}">${escapeHtml(c.status)}</span><br>
            <small style="color:${dTypeCls}; font-weight:700;">${escapeHtml(c.delay_type)}</small>
          </td>
          <td style="max-width:185px;"><strong>${escapeHtml(c.proxima_entrega)}</strong><br><small style="color:#64748b">${escapeHtml(c.responsavel_atual)}</small></td>
          <td style="max-width:250px; font-size:11.6px; color:#475569;" title="${escapeHtml(c.observacoes)}">${escapeHtml(obsShort)}</td>
          <td style="text-align:right; white-space:nowrap; font-weight:700; color:#dc2626;">${c.valor_anual ? fmtBRL(c.valor_anual) : "-"}</td>
        </tr>
      `;
    })
    .join("") || "<tr><td colspan='11' style='text-align:center; padding:22px;'>Nenhum processo crítico encontrado para este filtro.</td></tr>";
}

function exportCriticalCsv() {
  const rows = state.lastCriticalDisplayedRows || [];
  const sep = ";";
  const esc = (v) => `"${String(v ?? "").replace(/"/g, '""').replace(/\r?\n/g, " | ")}"`;
  const headers = [
    "Indice Criticidade", "Planos", "Demandante", "Protocolo SEI", "Objeto Completo",
    "Modalidade", "Risco", "Dias Atraso", "Tipo Atraso", "Status",
    "Parado Em", "Responsavel Atual", "Valor Anual", "Observacoes SEI"
  ];
  const lines = [headers.map(esc).join(sep)];
  for (const c of rows) {
    lines.push([
      c.criticality_score,
      (c.plans_shared || [c.plan]).join(" + "),
      c.demandante,
      c.sei,
      c.objeto || c.titulo,
      c.modalidade,
      c.nivel_risco,
      c.delay_days,
      c.delay_type,
      c.status,
      c.proxima_entrega,
      c.responsavel_atual,
      Number(c.valor_anual || 0).toFixed(2).replace(".", ","),
      c.observacoes || "",
    ].map(esc).join(sep));
  }
  const blob = new Blob(["\ufeff" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = "processos_criticos_recorte.csv";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

/* ============================================================================
   TAB 4C: PROCESSO CONTRATAÇÃO (MAPEAMENTO BPMN 2.0 / ESTILO BIZAGI)
   ============================================================================ */
async function loadProcessMap() {
  const extra = {};
  if (state.procPlan) extra.catalog_plan = state.procPlan;
  if (state.procModality) extra.catalog_modality = state.procModality;
  const qs = buildQueryParams(extra);

  const doc = await apiGet(`/api/process-map?${qs}`);
  state.cache.process = doc;
  if (doc.mode === "aggregate") {
    state.procPlan = doc.plan_catalog;
    state.procModality = doc.selected_modality;
  }

  if (doc.available_modalities && doc.available_modalities.length) {
    $("#procModSelect").innerHTML = doc.available_modalities
      .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
      .join("");
    $("#procModSelect").value = doc.selected_modality;
  }

  renderBizagiBpmn(doc);
}

function _wrapSvgLines(text, maxChars = 22, maxLines = 2) {
  const words = String(text || "").split(/\s+/);
  const lines = [];
  let cur = "";
  for (const w of words) {
    if (!cur) {
      cur = w;
    } else if ((cur + " " + w).length <= maxChars) {
      cur += " " + w;
    } else {
      lines.push(cur);
      cur = w;
      if (lines.length === maxLines - 1) break;
    }
  }
  if (cur && lines.length < maxLines) lines.push(cur);
  // Truncate last line if overflow
  if (lines.length === maxLines) {
    const joined = lines.join(" ");
    if (joined.length < text.length) {
      let last = lines[maxLines - 1];
      if (last.length > maxChars - 1) last = last.slice(0, maxChars - 2);
      lines[maxLines - 1] = last.replace(/[.,;:\s-]+$/, "") + "…";
    }
  }
  return lines;
}

function renderBizagiBpmn(doc) {
  const steps = doc.steps || [];
  const lanesHost = $("#bpmnStickyLanes");
  const host = $("#bpmnCanvasHost");
  if (!steps.length) {
    lanesHost.innerHTML = "";
    host.innerHTML = "<p style='padding:24px; color:#64748b;'>Nenhuma etapa configurada para esta modalidade.</p>";
    return;
  }

  // 1. Ordenar raias (papéis/áreas responsáveis) de forma lógica no fluxo
  const preferredOrder = [
    "DEMANDANTE / REQUISITANTE",
    "NAPC",
    "SEARE",
    "GAB-SAD ou GAB-DG",
    "GAB-DG",
    "GAB-SAD",
    "SECGA ou SECOMP",
    "SECGA",
    "SECOMP",
    "SOF",
    "GAB-SOF",
    "SECONT ou SEEDI",
    "SEEDI",
    "CODAQ",
    "ASJUR",
    "CPL",
    "SECONT",
    "SECONT ou GAB-SOF",
    "NUGOV",
  ];
  const uniqueLanes = [...new Set(steps.map((s) => s.responsible || "Não definido"))];
  uniqueLanes.sort((a, b) => {
    const ia = preferredOrder.indexOf(a);
    const ib = preferredOrder.indexOf(b);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return a.localeCompare(b);
  });

  // Contar handoffs (passagens de bastão entre raias) e métricas por fase
  let handoffs = 0;
  for (let i = 1; i < steps.length; i++) {
    if (steps[i].responsible !== steps[i - 1].responsible) handoffs++;
  }
  const phaseStats = {
    "1. Planejamento da Contratação (Fase Interna)": { count: 0, days: 0, short: "1. PLANEJAMENTO (FASE INTERNA)", color: "#0f4c5c", bg: "rgba(14,116,144,0.045)" },
    "2. Seleção do Fornecedor (Fase Externa)": { count: 0, days: 0, short: "2. SELEÇÃO DO FORNECEDOR (FASE EXTERNA)", color: "#b45309", bg: "rgba(217,119,6,0.05)" },
    "3. Gestão e Fiscalização do Contrato (Execução Contratual)": { count: 0, days: 0, short: "3. GESTÃO E FISCALIZAÇÃO (EXECUÇÃO)", color: "#047857", bg: "rgba(5,150,105,0.05)" },
  };
  for (const st of steps) {
    const p = phaseStats[st.lifecycle_phase] || phaseStats["1. Planejamento da Contratação (Fase Interna)"];
    p.count++;
    p.days += st.standard_days || 0;
  }

  const isSingle = doc.mode === "single_process" && doc.process;
  const singleBanner = $("#bpmnSingleBanner");
  if (isSingle) {
    const p = doc.process;
    const focusStep = p.focus_step_index !== null && p.focus_step_index !== undefined ? steps[p.focus_step_index] : null;
    const statusInfo = p.is_completed
      ? "Processo concluído em todas as etapas"
      : p.is_stopped
      ? `Parou / Morreu em: ${focusStep ? focusStep.code + " — " + focusStep.artifact : p.proxima_entrega}`
      : `Etapa atual (em andamento): ${focusStep ? focusStep.code + " — " + focusStep.artifact : p.proxima_entrega}`;

    singleBanner.style.display = "flex";
    singleBanner.className = `bpmn-single-banner${p.is_stopped ? " stopped" : ""}`;
    singleBanner.innerHTML = `
      <div style="flex:1; min-width:260px;">
        <div style="font-size:11px; text-transform:uppercase; letter-spacing:0.06em; color:#ccfbf1; font-weight:700;">
          🎯 Visão Gerencial Individual — ${escapeHtml(p.plan)} · SEI ${escapeHtml(p.sei)} · ${escapeHtml(p.demandante)}
        </div>
        <div style="font-size:15.5px; font-weight:800; margin-top:3px;">${escapeHtml(p.titulo)}</div>
        <div style="font-size:12.5px; margin-top:4px; color:#e2f5f3;">
          <strong>${escapeHtml(p.status)}</strong> (${escapeHtml(p.cumprimento)}) ·
          ${escapeHtml(statusInfo)} ·
          <strong>${p.deliveries_done}/${p.deliveries_total}</strong> etapas feitas
          ${p.total_elapsed_days !== null ? ` · <strong>${fmtInt(p.total_elapsed_days)} dias</strong> decorridos` : ""}
        </div>
      </div>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button type="button" class="btn" onclick="openContractDrawer('${escapeHtml(p.uid)}')">📄 Histórico SEI</button>
        <button type="button" class="btn" onclick="clearSingleFilter('search')">✕ Voltar à Visão Geral</button>
      </div>
    `;
  } else {
    singleBanner.style.display = "none";
    singleBanner.innerHTML = "";
  }

  // KPIs do topo da aba Processo Contratação
  $("#processKpis").innerHTML = isSingle
    ? `
    <div class="kpi-card hero">
      <div class="kpi-label">Processo (${escapeHtml(doc.process.sei)})</div>
      <div class="kpi-value">${doc.process.evolucao}%</div>
      <div class="kpi-sub">${doc.process.deliveries_done} de ${doc.process.deliveries_total} etapas · ${escapeHtml(doc.selected_modality)}</div>
    </div>
    <div class="kpi-card accent-blue">
      <div class="kpi-label">Tempo Total Decorrido</div>
      <div class="kpi-value">${doc.process.total_elapsed_days !== null ? fmtInt(doc.process.total_elapsed_days) + " d" : "N/D"}</div>
      <div class="kpi-sub">Ref.: ${fmtDateBR(doc.process.ref_date)} · ${fmtInt(uniqueLanes.length)} raias</div>
    </div>
    <div class="kpi-card ${doc.process.is_stopped ? "accent-danger" : "accent-teal"}">
      <div class="kpi-label">${doc.process.is_stopped ? "Parou / Morreu em" : doc.process.is_completed ? "Situação Final" : "Etapa Atual (Em Andamento)"}</div>
      <div class="kpi-value" style="font-size:17px;">${escapeHtml(doc.process.proxima_entrega || doc.process.status)}</div>
      <div class="kpi-sub">Responsável: <strong>${escapeHtml(doc.process.responsavel_atual)}</strong></div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Valor Anual / Prazo</div>
      <div class="kpi-value" style="font-size:20px;">${doc.process.valor_anual ? fmtBRLShort(doc.process.valor_anual) : "N/D"}</div>
      <div class="kpi-sub">Prazo conclusão: <strong>${fmtDateBR(doc.process.prazo_conclusao)}</strong></div>
    </div>
  `
    : `
    <div class="kpi-card hero">
      <div class="kpi-label">Fluxo Mapeado (${escapeHtml(doc.plan_catalog)})</div>
      <div class="kpi-value">${fmtInt(steps.length)} etapas</div>
      <div class="kpi-sub">${escapeHtml(doc.selected_modality)} · ${fmtInt(doc.total_standard_bdays)} d.u. padrão</div>
    </div>
    <div class="kpi-card accent-teal">
      <div class="kpi-label">Raias (Áreas / Papéis)</div>
      <div class="kpi-value">${fmtInt(uniqueLanes.length)} raias</div>
      <div class="kpi-sub"><strong>${fmtInt(handoffs)}</strong> passagens de bastão (handoffs)</div>
    </div>
    <div class="kpi-card accent-blue">
      <div class="kpi-label">1. Planejamento (Interna)</div>
      <div class="kpi-value">${phaseStats["1. Planejamento da Contratação (Fase Interna)"].count} etapas</div>
      <div class="kpi-sub">${phaseStats["1. Planejamento da Contratação (Fase Interna)"].days} dias úteis previstos</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">2. Seleção / 3. Gestão</div>
      <div class="kpi-value">${phaseStats["2. Seleção do Fornecedor (Fase Externa)"].count} / ${phaseStats["3. Gestão e Fiscalização do Contrato (Execução Contratual)"].count}</div>
      <div class="kpi-sub">Externa: ${phaseStats["2. Seleção do Fornecedor (Fase Externa)"].days} d.u. · Gestão: ${phaseStats["3. Gestão e Fiscalização do Contrato (Execução Contratual)"].days} d.u.</div>
    </div>
  `;

  // 2. Construir sequência de itens do diagrama (Início + Etapas + Gateways de transição de fase + Fim)
  const items = [];
  items.push({ kind: "start", lane: steps[0].responsible, phase: steps[0].lifecycle_phase, label: "Início" });
  for (let i = 0; i < steps.length; i++) {
    const st = steps[i];
    if (i > 0 && st.lifecycle_phase !== steps[i - 1].lifecycle_phase) {
      const gwTitle = st.lifecycle_phase.startsWith("2.")
        ? "Aprovação Interna / Edital"
        : "Homologação / Formalização";
      items.push({ kind: "gateway", lane: st.responsible, phase: st.lifecycle_phase, label: gwTitle });
    }
    items.push({ kind: "task", lane: st.responsible, phase: st.lifecycle_phase, step: st, index: i });
  }
  const lastSt = steps[steps.length - 1];
  items.push({ kind: "end", lane: lastSt.responsible, phase: lastSt.lifecycle_phase, label: "Execução Contratual" });

  // 3. Geometria do diagrama BPMN (estilo Bizagi)
  const poolTitleW = 36;
  const laneLabelW = 152;
  const leftOffset = poolTitleW + laneLabelW;
  const headerH = 54;
  const laneH = 112;
  const taskW = 166;
  const taskH = 74;
  const colGap = 38;
  const eventW = 48;
  const gwW = 54;

  // Calcular posição X de cada item
  let curX = leftOffset + 26;
  const positioned = items.map((it) => {
    const w = it.kind === "task" ? taskW : it.kind === "gateway" ? gwW : eventW;
    const laneIdx = uniqueLanes.indexOf(it.lane);
    const cy = headerH + laneIdx * laneH + laneH / 2;
    const node = {
      ...it,
      laneIdx,
      x: curX,
      w,
      cx: curX + w / 2,
      cy,
      leftX: curX,
      rightX: curX + w,
    };
    curX += w + colGap;
    return node;
  });

  const totalW = curX + 24;
  const totalH = headerH + uniqueLanes.length * laneH + 10;

  // Agrupar segmentos contínuos de fases no eixo X para desenhar as 3 colunas de fundo e cabeçalhos
  const phaseSpans = [];
  for (const n of positioned) {
    const lastSpan = phaseSpans[phaseSpans.length - 1];
    if (!lastSpan || lastSpan.phase !== n.phase) {
      phaseSpans.push({
        phase: n.phase,
        startX: lastSpan ? lastSpan.endX : leftOffset,
        endX: n.rightX + colGap / 2,
      });
    } else {
      lastSpan.endX = n.rightX + colGap / 2;
    }
  }
  if (phaseSpans.length) {
    phaseSpans[phaseSpans.length - 1].endX = totalW;
  }

  // 4. Montar SVG fixo das raias (CSS position: sticky, zero tremor)
  const lanesParts = [];
  lanesParts.push(`
    <svg id="bizagiLanesSvg" xmlns="http://www.w3.org/2000/svg" width="${leftOffset}" height="${totalH}" viewBox="0 0 ${leftOffset} ${totalH}" data-base-w="${leftOffset}" data-base-h="${totalH}" style="font-family: Inter, Segoe UI, sans-serif; display:block;">
      <rect x="1" y="1" width="${poolTitleW}" height="${totalH - 2}" rx="6" fill="#15363f" />
      <text x="${poolTitleW / 2 + 4}" y="${totalH / 2}" fill="#ffffff" font-size="12" font-weight="800"
            text-anchor="middle" letter-spacing="1.2" transform="rotate(-90 ${poolTitleW / 2 + 4} ${totalH / 2})">
        PROCESSO DE CONTRATAÇÃO — ${escapeHtml(doc.selected_modality.toUpperCase())}
      </text>
      <rect x="${poolTitleW}" y="1" width="${laneLabelW}" height="${headerH}" fill="#1e444e" stroke="#15363f" stroke-width="1" />
      <text x="${poolTitleW + laneLabelW / 2}" y="${headerH / 2 + 4}" fill="#e2f5f3" font-size="11" font-weight="700" text-anchor="middle">RAIAS / PAPÉIS</text>
  `);
  uniqueLanes.forEach((lane, idx) => {
    const y = headerH + idx * laneH;
    const laneCount = steps.filter((s) => s.responsible === lane).length;
    const labelBg = idx % 2 === 0 ? "#f1f5f9" : "#e8eef3";
    lanesParts.push(`<rect x="${poolTitleW}" y="${y}" width="${laneLabelW}" height="${laneH}" fill="${labelBg}" stroke="#cbd5e1" stroke-width="1" />`);
    const laneLines = _wrapSvgLines(lane, 18, 2);
    const startTextY = y + laneH / 2 - (laneLines.length === 2 ? 12 : 4);
    laneLines.forEach((ln, li) => {
      lanesParts.push(`
        <text x="${poolTitleW + laneLabelW / 2}" y="${startTextY + li * 14}" fill="#0f172a" font-size="11" font-weight="700" text-anchor="middle">
          ${escapeHtml(ln)}
        </text>
      `);
    });
    lanesParts.push(`
      <text x="${poolTitleW + laneLabelW / 2}" y="${startTextY + laneLines.length * 14 + 4}" fill="#64748b" font-size="10" font-weight="600" text-anchor="middle">
        ${laneCount} ${laneCount === 1 ? "etapa" : "etapas"}
      </text>
    `);
  });
  lanesParts.push(`<line x1="${leftOffset - 1}" y1="1" x2="${leftOffset - 1}" y2="${totalH - 1}" stroke="#15363f" stroke-width="2" />`);
  lanesParts.push(`<rect x="1" y="1" width="${leftOffset - 1}" height="${totalH - 2}" fill="none" stroke="#15363f" stroke-width="2" />`);
  lanesParts.push(`</svg>`);
  lanesHost.innerHTML = lanesParts.join("");

  // 5. Montar SVG vetorial completo do fluxo (à direita da coluna fixa)
  const flowW = totalW - leftOffset;
  const svgParts = [];
  svgParts.push(`
    <svg id="bizagiBpmnSvg" xmlns="http://www.w3.org/2000/svg" width="${flowW}" height="${totalH}" viewBox="${leftOffset} 0 ${flowW} ${totalH}" data-base-w="${flowW}" data-base-h="${totalH}" data-full-w="${totalW}" data-left-offset="${leftOffset}" style="font-family: Inter, Segoe UI, sans-serif; display:block;">
      <defs>
        <marker id="bpmnArrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569" />
        </marker>
        <marker id="bpmnArrowHandoff" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#0f766e" />
        </marker>
        <filter id="nodeShadow" x="-8%" y="-8%" width="116%" height="122%">
          <feDropShadow dx="0" dy="2" stdDeviation="2" flood-color="#0f172a" flood-opacity="0.08" />
        </filter>
      </defs>
  `);

  // Moldura externa da área de fluxo
  svgParts.push(`<rect x="${leftOffset}" y="1" width="${flowW - 2}" height="${totalH - 2}" fill="#ffffff" stroke="#15363f" stroke-width="2" />`);

  // Fundos e cabeçalhos das 3 Fases atravessando o diagrama
  for (let i = 0; i < phaseSpans.length; i++) {
    const sp = phaseSpans[i];
    const meta = phaseStats[sp.phase] || phaseStats["1. Planejamento da Contratação (Fase Interna)"];
    const w = Math.max(40, sp.endX - sp.startX);
    svgParts.push(`<rect x="${sp.startX}" y="${headerH}" width="${w}" height="${totalH - headerH - 2}" fill="${meta.bg}" />`);
    svgParts.push(`<rect x="${sp.startX}" y="1" width="${w}" height="${headerH}" fill="${meta.color}" stroke="#ffffff" stroke-width="1" />`);
    svgParts.push(`
      <text x="${sp.startX + w / 2}" y="23" fill="#ffffff" font-size="11.5" font-weight="800" text-anchor="middle">
        ${escapeHtml(meta.short)}
      </text>
      <text x="${sp.startX + w / 2}" y="41" fill="#e2f5f3" font-size="10.5" font-weight="600" text-anchor="middle">
        ${meta.count} etapas · ${meta.days} dias úteis padrão
      </text>
    `);
    if (i > 0) {
      svgParts.push(`<line x1="${sp.startX}" y1="${headerH}" x2="${sp.startX}" y2="${totalH - 2}" stroke="${meta.color}" stroke-width="1.6" stroke-dasharray="6 4" opacity="0.6" />`);
    }
  }

  // Linhas horizontais divisórias das raias
  uniqueLanes.forEach((lane, idx) => {
    const y = headerH + idx * laneH;
    svgParts.push(`<line x1="${leftOffset}" y1="${y + laneH}" x2="${totalW - 2}" y2="${y + laneH}" stroke="#cbd5e1" stroke-width="1" />`);
  });

  // Conectores ortogonais (Sequence Flows) entre nós consecutivos
  for (let i = 0; i < positioned.length - 1; i++) {
    const a = positioned[i];
    const b = positioned[i + 1];
    const isHandoff = a.laneIdx !== b.laneIdx;
    const isFutureEdge =
      isSingle &&
      ((b.kind === "task" && b.step.stage_state === "future") ||
        (a.kind === "task" && (a.step.stage_state === "future" || a.step.stage_state === "stopped_here" || a.step.stage_state === "current")));
    const strokeCol = isFutureEdge ? "#cbd5e1" : (isHandoff ? "#0f766e" : "#475569");
    const marker = isHandoff && !isFutureEdge ? "url(#bpmnArrowHandoff)" : "url(#bpmnArrow)";
    const dashAttr = isFutureEdge ? 'stroke-dasharray="5 4"' : "";
    const x1 = a.rightX;
    const y1 = a.cy;
    const x2 = b.leftX - 2;
    const y2 = b.cy;

    if (!isHandoff) {
      svgParts.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${strokeCol}" stroke-width="1.8" ${dashAttr} marker-end="${marker}" />`);
    } else {
      const midX = x1 + (x2 - x1) / 2;
      svgParts.push(`
        <path d="M ${x1} ${y1} L ${midX} ${y1} L ${midX} ${y2} L ${x2} ${y2}"
              fill="none" stroke="${strokeCol}" stroke-width="1.9" ${dashAttr} stroke-linejoin="round" marker-end="${marker}" />
      `);
    }
  }

  // Nós BPMN (Start, Tasks, Gateways, End)
  let focusNodePos = null;
  for (const n of positioned) {
    if (n.kind === "start") {
      svgParts.push(`
        <g>
          <circle cx="${n.cx}" cy="${n.cy}" r="18" fill="#dcfce7" stroke="#15803d" stroke-width="2.5" filter="url(#nodeShadow)" />
          <polygon points="${n.cx - 4},${n.cy - 6} ${n.cx + 7},${n.cy} ${n.cx - 4},${n.cy + 6}" fill="#15803d" />
          <text x="${n.cx}" y="${n.cy + 31}" fill="#166534" font-size="10" font-weight="700" text-anchor="middle">Início</text>
        </g>
      `);
    } else if (n.kind === "end") {
      const endOpacity = isSingle && !doc.process.is_completed ? 'opacity="0.4"' : "";
      svgParts.push(`
        <g ${endOpacity}>
          <circle cx="${n.cx}" cy="${n.cy}" r="18" fill="#fee2e2" stroke="#b91c1c" stroke-width="4" filter="url(#nodeShadow)" />
          <circle cx="${n.cx}" cy="${n.cy}" r="12" fill="none" stroke="#b91c1c" stroke-width="1.5" />
          <text x="${n.cx}" y="${n.cy + 31}" fill="#991b1b" font-size="10" font-weight="700" text-anchor="middle">Fim / Execução</text>
        </g>
      `);
    } else if (n.kind === "gateway") {
      const r = 19;
      svgParts.push(`
        <g>
          <polygon points="${n.cx},${n.cy - r} ${n.cx + r},${n.cy} ${n.cx},${n.cy + r} ${n.cx - r},${n.cy}"
                   fill="#fef3c7" stroke="#b45309" stroke-width="2.2" filter="url(#nodeShadow)" />
          <text x="${n.cx}" y="${n.cy + 4}" fill="#92400e" font-size="13" font-weight="800" text-anchor="middle">✓</text>
          <text x="${n.cx}" y="${n.cy + 33}" fill="#92400e" font-size="9.5" font-weight="700" text-anchor="middle">${escapeHtml(n.label)}</text>
        </g>
      `);
    } else if (n.kind === "task") {
      const st = n.step;
      const x = n.x;
      const y = n.cy - taskH / 2;
      const titleLines = _wrapSvgLines(st.artifact, 23, 2);

      let fill = "#ffffff";
      let stroke = "#0f766e";
      let badgeFill = "#ccfbf1";
      let badgeText = "#115e59";
      let extraOpacity = "";
      let extraDash = "";
      let footerTxt = "";
      let topRightTxt = `${st.standard_days} d.u.`;
      let indicatorSvg = "";

      if (isSingle) {
        const ss = st.stage_state;
        const dDays = st.days_in_stage;
        if (ss === "done_on_time") {
          fill = "#ecfdf5";
          stroke = "#059669";
          badgeFill = "#d1fae5";
          badgeText = "#065f46";
          topRightTxt = st.actual_date ? fmtDateBR(st.actual_date).slice(0, 5) : "✓";
          footerTxt = dDays !== null ? `✓ ${dDays}d nesta etapa (no prazo)` : "✓ Concluída no prazo";
        } else if (ss === "done_delayed") {
          fill = "#fff7ed";
          stroke = "#ea580c";
          badgeFill = "#ffedd5";
          badgeText = "#9a3412";
          topRightTxt = st.actual_date ? fmtDateBR(st.actual_date).slice(0, 5) : "⚠";
          const sl = st.compliance_days !== null ? ` (${st.compliance_days} d.u.)` : "";
          footerTxt = dDays !== null ? `⚠ ${dDays}d na etapa${sl}` : `⚠ Atraso${sl}`;
        } else if (ss === "current") {
          focusNodePos = n;
          fill = "#eff6ff";
          stroke = "#2563eb";
          badgeFill = "#dbeafe";
          badgeText = "#1e40af";
          topRightTxt = "EM ANDAMENTO";
          footerTxt = dDays !== null ? `● Há ${dDays} dias nesta etapa` : "● Etapa atual em execução";
          indicatorSvg = `
            <rect class="bpmn-pulse-ring" x="${x - 3}" y="${y - 3}" width="${taskW + 6}" height="${taskH + 6}" rx="12"
                  fill="none" stroke="#2563eb" stroke-width="3" />
            <g class="bpmn-pointer-float">
              <rect x="${n.cx - 54}" y="${y - 30}" width="108" height="20" rx="10" fill="#1d4ed8" />
              <text x="${n.cx}" y="${y - 16.5}" fill="#ffffff" font-size="9.5" font-weight="800" text-anchor="middle">▼ ESTÁ AQUI</text>
              <polygon points="${n.cx - 6},${y - 10} ${n.cx + 6},${y - 10} ${n.cx},${y - 2}" fill="#1d4ed8" />
            </g>
          `;
        } else if (ss === "stopped_here") {
          focusNodePos = n;
          fill = "#fef2f2";
          stroke = "#dc2626";
          badgeFill = "#fee2e2";
          badgeText = "#991b1b";
          const stopLabel = doc.process.status === "Suspensa" ? "⏸ SUSPENSA AQUI" : "✕ PAROU / MORREU AQUI";
          topRightTxt = doc.process.status.toUpperCase();
          footerTxt = dDays !== null ? `✕ Parado há ${dDays} dias` : `✕ Processo ${doc.process.status.toLowerCase()}`;
          indicatorSvg = `
            <rect x="${x - 3}" y="${y - 3}" width="${taskW + 6}" height="${taskH + 6}" rx="12"
                  fill="none" stroke="#dc2626" stroke-width="3.5" stroke-dasharray="6 3" />
            <g>
              <rect x="${n.cx - 70}" y="${y - 30}" width="140" height="20" rx="10" fill="#dc2626" />
              <text x="${n.cx}" y="${y - 16.5}" fill="#ffffff" font-size="9.2" font-weight="800" text-anchor="middle">${stopLabel}</text>
              <polygon points="${n.cx - 6},${y - 10} ${n.cx + 6},${y - 10} ${n.cx},${y - 2}" fill="#dc2626" />
            </g>
          `;
        } else {
          // future
          fill = "#f8fafc";
          stroke = "#94a3b8";
          badgeFill = "#e2e8f0";
          badgeText = "#64748b";
          extraOpacity = 'opacity="0.48"';
          extraDash = 'stroke-dasharray="5 3"';
          footerTxt = doc.process.is_stopped ? "Não executada" : "Etapa futura";
        }
      } else {
        const hl = state.bpmnHighlight;
        if (hl && st.risk_level === "Crítico") {
          fill = "#fef2f2";
          stroke = "#dc2626";
          badgeFill = "#fee2e2";
          badgeText = "#991b1b";
        } else if (hl && st.risk_level === "Atenção") {
          fill = "#fffbeb";
          stroke = "#d97706";
          badgeFill = "#fef3c7";
          badgeText = "#92400e";
        }
        footerTxt = `${st.hist_delay_rate_pct}% atraso · ${st.hist_avg_delay_bdays}d méd.`;
      }

      svgParts.push(`
        <g class="bpmn-node" data-step-idx="${n.index}" ${extraOpacity} onclick="selectBpmnStep(${n.index})">
          ${indicatorSvg}
          <rect class="task-box" x="${x}" y="${y}" width="${taskW}" height="${taskH}" rx="9"
                fill="${fill}" stroke="${stroke}" stroke-width="${isSingle && (st.stage_state === "current" || st.stage_state === "stopped_here") ? "2.8" : "2"}" ${extraDash} filter="url(#nodeShadow)" />
          <rect x="${x + 7}" y="${y + 6}" width="38" height="16" rx="4" fill="${badgeFill}" />
          <text x="${x + 26}" y="${y + 17.5}" fill="${badgeText}" font-size="9.5" font-weight="800" text-anchor="middle">${escapeHtml(st.code)}</text>
          <text x="${x + taskW - 8}" y="${y + 17.5}" fill="#475569" font-size="9" font-weight="700" text-anchor="end">${escapeHtml(topRightTxt)}</text>
          ${titleLines
            .map(
              (ln, li) => `
              <text x="${x + 9}" y="${y + 37 + li * 13}" fill="#0f172a" font-size="10.8" font-weight="700">
                ${escapeHtml(ln)}
              </text>
            `
            )
            .join("")}
          <text x="${x + 9}" y="${y + taskH - 7}" fill="${badgeText}" font-size="9.2" font-weight="700">
            ${escapeHtml(footerTxt)}
          </text>
        </g>
      `);
    }
  }

  svgParts.push(`</svg>`);
  host.innerHTML = svgParts.join("");
  applyBpmnZoom();

  // Auto-scroll suave até a etapa atual (pulsando) ou ponto onde o processo parou/morreu
  if (isSingle && focusNodePos) {
    const vp = $("#bpmnViewport");
    const targetScrollX = Math.max(0, (focusNodePos.cx - leftOffset) * state.bpmnZoom - vp.clientWidth / 2 + 90);
    const targetScrollY = Math.max(0, focusNodePos.cy * state.bpmnZoom - vp.clientHeight / 2);
    vp.scrollTo({ left: targetScrollX, top: targetScrollY, behavior: "smooth" });
    selectBpmnStep(focusNodePos.index);
  }
}

function applyBpmnZoom() {
  const lanesSvg = document.getElementById("bizagiLanesSvg");
  const flowSvg = document.getElementById("bizagiBpmnSvg");
  if (lanesSvg) {
    const bw = Number(lanesSvg.dataset.baseW);
    const bh = Number(lanesSvg.dataset.baseH);
    lanesSvg.setAttribute("width", Math.round(bw * state.bpmnZoom));
    lanesSvg.setAttribute("height", Math.round(bh * state.bpmnZoom));
  }
  if (flowSvg) {
    const bw = Number(flowSvg.dataset.baseW);
    const bh = Number(flowSvg.dataset.baseH);
    flowSvg.setAttribute("width", Math.round(bw * state.bpmnZoom));
    flowSvg.setAttribute("height", Math.round(bh * state.bpmnZoom));
  }
  $("#bpmnZoomLabel").textContent = `${Math.round(state.bpmnZoom * 100)}%`;
}

window.selectBpmnStep = function (idx) {
  const doc = state.cache.process;
  if (!doc || !doc.steps || !doc.steps[idx]) return;
  const st = doc.steps[idx];

  $$("#bizagiBpmnSvg .bpmn-node").forEach((el) => {
    el.classList.toggle("selected", Number(el.dataset.stepIdx) === idx);
  });

  if (doc.mode === "single_process" && doc.process) {
    const stateLabels = {
      done_on_time: ["Concluída no Prazo", "badge-ok"],
      done_delayed: ["Concluída com Atraso", "badge-warn"],
      current: ["● Etapa Atual (Em Andamento)", "badge-blue"],
      stopped_here: [`✕ Processo ${doc.process.status} nesta Etapa`, "badge-danger"],
      future: ["Etapa Futura / Não Alcançada", "badge-muted"],
    };
    const [stLbl, stCls] = stateLabels[st.stage_state] || ["Etapa", "badge-muted"];
    $("#bpmnStepInspector").innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-bottom:8px;">
        <div>
          <span class="badge badge-teal">${escapeHtml(st.code)} (${escapeHtml(st.canonical_code || st.code)})</span>
          <span class="badge badge-blue">${escapeHtml(st.lifecycle_phase)}</span>
          <span class="badge ${stCls}">${escapeHtml(stLbl)}</span>
          <h3 style="font-size:15px; color:var(--sidebar-bg); margin-top:6px;">${escapeHtml(st.artifact)}</h3>
        </div>
        <div style="text-align:right; font-size:12px; color:var(--text-secondary);">
          <div>Raia / Responsável: <strong>${escapeHtml(st.responsible)}</strong></div>
          <div>Processo SEI: <strong>${escapeHtml(doc.process.sei)}</strong></div>
        </div>
      </div>
      <div class="detail-meta-grid" style="margin-bottom:0;">
        <div class="detail-meta-box"><small>Dias Reais nesta Etapa</small><strong style="color:${st.stage_state === "stopped_here" || st.stage_state === "done_delayed" ? "#dc2626" : "#0f172a"}">${st.days_in_stage !== null ? fmtInt(st.days_in_stage) + " dias corridos" : "Não iniciada"}</strong></div>
        <div class="detail-meta-box"><small>Data Planejada</small><strong>${fmtDateBR(st.planned_date)}</strong></div>
        <div class="detail-meta-box"><small>Data Realizada</small><strong>${fmtDateBR(st.actual_date)}</strong></div>
        <div class="detail-meta-box"><small>Prazo Normativo</small><strong>${st.standard_days} dias úteis</strong></div>
        <div class="detail-meta-box"><small>Saldo SLA da Etapa</small><strong style="color:${st.compliance_days !== null && st.compliance_days < 0 ? "#dc2626" : "#065f46"}">${st.compliance_days !== null ? (st.compliance_days >= 0 ? "+" : "") + st.compliance_days + " d.u." : "-"}</strong></div>
      </div>
    `;
    return;
  }

  const rCls = st.risk_level === "Crítico" ? "badge-danger" : st.risk_level === "Atenção" ? "badge-warn" : st.risk_level === "Amostra insuf." ? "badge-muted" : "badge-ok";
  $("#bpmnStepInspector").innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:12px; flex-wrap:wrap; margin-bottom:8px;">
      <div>
        <span class="badge badge-teal">${escapeHtml(st.code)}</span>
        <span class="badge badge-blue">${escapeHtml(st.lifecycle_phase)}</span>
        <span class="badge ${rCls}">Risco Histórico: ${escapeHtml(st.risk_level)}</span>
        <h3 style="font-size:15px; color:var(--sidebar-bg); margin-top:6px;">${escapeHtml(st.artifact)}</h3>
      </div>
      <div style="text-align:right; font-size:12px; color:var(--text-secondary);">
        <div>Raia / Responsável: <strong>${escapeHtml(st.responsible)}</strong></div>
        <div>Ordem na modalidade: <strong>#${st.sequence}</strong> · Acumulado: <strong>${st.cumulative_days} d.u.</strong></div>
      </div>
    </div>
    <div class="detail-meta-grid" style="margin-bottom:0;">
      <div class="detail-meta-box"><small>Prazo Normativo</small><strong>${st.standard_days} dias úteis</strong></div>
      <div class="detail-meta-box"><small>Prazo Realista Estimado</small><strong>${st.realistic_days} dias úteis</strong></div>
      <div class="detail-meta-box"><small>Entregas Em Dia / Atraso</small><strong>${fmtInt(st.hist_on_time)} / <span style="color:#dc2626">${fmtInt(st.hist_delayed)}</span></strong></div>
      <div class="detail-meta-box"><small>Taxa de Atraso Histórica</small><strong style="color:${st.hist_delay_rate_pct >= 50 ? "#dc2626" : "#0f172a"}">${st.hist_delay_rate_pct}%</strong></div>
      <div class="detail-meta-box"><small>Atraso Médio / Mediano</small><strong>${st.hist_avg_delay_bdays} d.u. / ${st.hist_median_delay_bdays} d.u.</strong></div>
    </div>
  `;
};

function exportBpmnSvg() {
  const lanesSvg = document.getElementById("bizagiLanesSvg");
  const flowSvg = document.getElementById("bizagiBpmnSvg");
  if (!flowSvg) return;
  const fullW = Number(flowSvg.dataset.fullW || flowSvg.dataset.baseW);
  const fullH = Number(flowSvg.dataset.baseH);
  const lanesInner = lanesSvg ? lanesSvg.innerHTML : "";
  const combined = `<svg xmlns="http://www.w3.org/2000/svg" width="${fullW}" height="${fullH}" viewBox="0 0 ${fullW} ${fullH}" style="font-family: Inter, Segoe UI, sans-serif;">${flowSvg.innerHTML}${lanesInner}</svg>`;
  const blob = new Blob([combined], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  const modSlug = (state.procModality || "processo").toLowerCase().replace(/[^a-z0-9]+/g, "_");
  a.href = url;
  a.download = `mapa_processo_bpmn_${modSlug}.svg`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

/* ============================================================================
   TAB 5: DOCUMENTAÇÃO NECESSÁRIA & SIMULADOR DE PRAZOS
   ============================================================================ */
async function loadDocumentation() {
  const params = new URLSearchParams();
  if (state.docPlan) params.set("plan", state.docPlan);
  if (state.docModality) params.set("modalidade", state.docModality);
  if (state.filters.demandante !== "Todos") params.set("demandante", state.filters.demandante);
  if (state.filters.categoria !== "Todos") params.set("categoria", state.filters.categoria);

  const doc = await apiGet(`/api/documentation?${params.toString()}`);
  state.cache.docs = doc;
  state.docPlan = doc.plan_catalog;
  state.docModality = doc.selected_modality;

  $("#docModSelect").innerHTML = doc.available_modalities
    .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
    .join("");
  $("#docModSelect").value = doc.selected_modality;

  const extra = Math.max(0, Math.round(doc.total_realistic_bdays - doc.total_standard_bdays));
  $("#docKpis").innerHTML = `
    <div class="kpi-card hero">
      <div class="kpi-label">Documentos / Entregas</div>
      <div class="kpi-value">${fmtInt(doc.total_steps)}</div>
      <div class="kpi-sub">${escapeHtml(doc.selected_modality)}</div>
    </div>
    <div class="kpi-card accent-teal">
      <div class="kpi-label">Prazo Normativo Padrão</div>
      <div class="kpi-value">${fmtInt(doc.total_standard_bdays)} d.u.</div>
      <div class="kpi-sub">≈ ${Math.round(doc.total_standard_bdays * 1.43)} dias corridos</div>
    </div>
    <div class="kpi-card accent-warn">
      <div class="kpi-label">Prazo Realista (c/ Histórico)</div>
      <div class="kpi-value" style="color:var(--warn-text)">${Math.round(doc.total_realistic_bdays)} d.u.</div>
      <div class="kpi-sub">+${extra} dias úteis de margem recomendada</div>
    </div>
    <div class="kpi-card accent-danger">
      <div class="kpi-label">Documentos Críticos</div>
      <div class="kpi-value" style="color:var(--danger-bar)">${doc.steps.filter((s) => s.risk_level === "Crítico").length}</div>
      <div class="kpi-sub">${escapeHtml(doc.risk_methodology || "Risco = taxa × mediana (teto 25 d.u.), mín. 5 entregas")}</div>
    </div>
  `;

  renderDocStepsTable(doc);

  await runSimulator();
}

function renderDocStepsTable(doc) {
  const docRows = sortTableRows("docStepsTable", (doc && doc.steps) || []);
  $("#docStepsTbody").innerHTML = docRows
    .map((st) => {
      const rCls = st.risk_level === "Crítico" ? "badge-danger" : st.risk_level === "Atenção" ? "badge-warn" : st.risk_level === "Amostra insuf." ? "badge-muted" : "badge-ok";
      return `
        <tr>
          <td>${st.sequence}</td>
          <td><strong>${escapeHtml(st.code)}</strong></td>
          <td><strong>${escapeHtml(st.artifact)}</strong></td>
          <td><small>${escapeHtml(st.macro_phase)}</small></td>
          <td>${escapeHtml(st.responsible)}</td>
          <td style="text-align:right">${st.standard_days} d.u.</td>
          <td style="text-align:right; color:#64748b">${st.cumulative_days} d.u.</td>
          <td style="text-align:right; font-weight:700; color:${st.hist_delay_rate_pct >= 50 ? "#dc2626" : "#0f172a"}">${st.hist_delay_rate_pct}% (${st.hist_avg_delay_bdays}d)</td>
          <td style="text-align:right; font-weight:700;">${st.realistic_days} d.u.</td>
          <td><span class="badge ${rCls}">${st.risk_level}</span></td>
        </tr>
      `;
    })
    .join("");
}

async function runSimulator() {
  if (!state.docModality) return;
  const res = await apiPost("/api/simulator", {
    plan: state.docPlan,
    modalidade: state.docModality,
    target_date: $("#simDate").value || "2027-06-30",
    mode: $("#simMode").value,
  });
  if (res.error) return;
  state.cache.sim = res;

  const sm = res.summary;
  if (sm.mode === "backward") {
    $("#simSummary").innerHTML = `
      <div class="kpi-card accent-teal">
        <div class="kpi-label">Data Desejada de Conclusão</div>
        <div class="kpi-value">${fmtDateBR(sm.target_conclusion_date)}</div>
        <div class="kpi-sub">Alvo definido para assinatura/publicação</div>
      </div>
      <div class="kpi-card accent-blue">
        <div class="kpi-label">Início Recomendado (Padrão)</div>
        <div class="kpi-value">${fmtDateBR(sm.recommended_start_normative)}</div>
        <div class="kpi-sub">${sm.total_standard_bdays} dias úteis (considerando feriados TSE)</div>
      </div>
      <div class="kpi-card accent-danger">
        <div class="kpi-label">Início Seguro (Realista)</div>
        <div class="kpi-value" style="color:var(--danger-bar)">${fmtDateBR(sm.recommended_start_realistic)}</div>
        <div class="kpi-sub">${sm.total_realistic_bdays} d.u. (+${sm.extra_buffer_bdays} d.u. de margem histórica)</div>
      </div>
    `;
  } else {
    $("#simSummary").innerHTML = `
      <div class="kpi-card accent-blue">
        <div class="kpi-label">Data de Início</div>
        <div class="kpi-value">${fmtDateBR(sm.start_date)}</div>
        <div class="kpi-sub">Abertura do processo</div>
      </div>
      <div class="kpi-card accent-teal">
        <div class="kpi-label">Conclusão Prevista (Padrão)</div>
        <div class="kpi-value">${fmtDateBR(sm.projected_end_normative)}</div>
        <div class="kpi-sub">${sm.total_standard_bdays} dias úteis</div>
      </div>
      <div class="kpi-card accent-warn">
        <div class="kpi-label">Conclusão Realista (c/ Atrasos)</div>
        <div class="kpi-value" style="color:var(--warn-text)">${fmtDateBR(sm.projected_end_realistic)}</div>
        <div class="kpi-sub">${sm.total_realistic_bdays} d.u. (+${sm.extra_buffer_bdays} d.u.)</div>
      </div>
    `;
  }

  renderSimTable(res);
}

function renderSimTable(res) {
  const simRows = sortTableRows("simTable", (res && res.schedule) || []);
  $("#simTbody").innerHTML = simRows
    .map((r) => {
      const rCls = r.risk_level === "Crítico" ? "badge-danger" : r.risk_level === "Atenção" ? "badge-warn" : r.risk_level === "Amostra insuf." ? "badge-muted" : "badge-ok";
      return `
        <tr>
          <td>${r.sequence}</td>
          <td><strong>${escapeHtml(r.artifact)}</strong></td>
          <td>${escapeHtml(r.responsible)}</td>
          <td style="text-align:right">${r.standard_days} d.u.</td>
          <td style="text-align:right">${r.realistic_days} d.u.</td>
          <td style="white-space:nowrap; font-weight:600;">${fmtDateBR(r.normative_date)}</td>
          <td style="white-space:nowrap; font-weight:700; color:#b45309;">${fmtDateBR(r.realistic_date)}</td>
          <td><span class="badge ${rCls}">${r.risk_level}</span></td>
        </tr>
      `;
    })
    .join("");
}

/* ============================================================================
   TAB 6: DIAGNÓSTICO COM IA + CHAT
   ============================================================================ */
function startAiLoadingModal() {
  const backdrop = $("#aiLoadingModalBackdrop");
  const scopeParts = [];
  if (state.filters.plan !== "Todos") scopeParts.push(state.filters.plan);
  if (state.filters.demandante !== "Todos") scopeParts.push(state.filters.demandante);
  if (state.filters.modalidade !== "Todos") scopeParts.push(state.filters.modalidade);
  if (state.filters.categoria !== "Todos") scopeParts.push(state.filters.categoria);
  $("#aiModalScope").textContent = scopeParts.length ? `Recorte: ${scopeParts.join(" · ")}` : "Recorte: Visão Consolidada";

  const stepMeta = [
    { pct: 22, text: "Consolidando indicadores e gargalos do recorte..." },
    { pct: 48, text: "Minerando histórico SEI e causas de insucesso..." },
    { pct: 74, text: "Consultando motor Gemini disponível na API..." },
    { pct: 90, text: "Redigindo parecer executivo e plano de ação..." },
  ];

  const setStage = (idx) => {
    const m = stepMeta[Math.min(idx, stepMeta.length - 1)];
    $("#aiModalProgressFill").style.width = `${m.pct}%`;
    $("#aiModalPercent").textContent = `${m.pct}%`;
    $("#aiModalStatusText").textContent = m.text;
    $$("#aiModalSteps .ai-step-item").forEach((el, i) => {
      el.classList.remove("active", "done");
      const icon = el.querySelector(".ai-step-icon");
      if (i < idx) {
        el.classList.add("done");
        icon.textContent = "✓";
      } else if (i === idx) {
        el.classList.add("active");
        icon.textContent = "◌";
      } else {
        icon.textContent = "○";
      }
    });
  };

  setStage(0);
  backdrop.classList.add("open");

  const timers = [
    setTimeout(() => setStage(1), 650),
    setTimeout(() => setStage(2), 1450),
    setTimeout(() => setStage(3), 2600),
  ];

  return async function finishAiLoadingModal(success = true) {
    timers.forEach(clearTimeout);
    $$("#aiModalSteps .ai-step-item").forEach((el) => {
      el.classList.remove("active");
      el.classList.add("done");
      el.querySelector(".ai-step-icon").textContent = "✓";
    });
    $("#aiModalProgressFill").style.width = "100%";
    $("#aiModalPercent").textContent = "100%";
    $("#aiModalStatusText").textContent = success
      ? "Parecer concluído! Exibindo resultados..."
      : "Diagnóstico analítico pronto.";
    await new Promise((r) => setTimeout(r, 420));
    backdrop.classList.remove("open");
  };
}

async function loadAIDiagnosis(useGemini = false) {
  let finishModal = null;
  if (useGemini) {
    finishModal = startAiLoadingModal();
  } else {
    setLoading(true);
  }
  try {
    const apiKey = $("#geminiKeyInput").value.trim() || sessionStorage.getItem("gemini_api_key") || "";
    if ($("#geminiKeyInput").value.trim()) {
      sessionStorage.setItem("gemini_api_key", $("#geminiKeyInput").value.trim());
    }

    const diag = await apiPost("/api/ai/diagnose", {
      ...state.filters,
      use_gemini: useGemini,
      api_key: apiKey || null,
    });
    state.cache.ai = diag;
    if (finishModal) {
      await finishModal(Boolean(diag.llm_narrative));
      finishModal = null;
    }

    $("#aiScopeTitle").textContent = diag.scope_label;
    $("#aiExecSummary").textContent = diag.executive_summary;

    const hc = $("#aiHealthCircle");
    hc.textContent = diag.health.score;
    hc.className = `health-circle health-${diag.health.level}`;
    $("#aiHealthGrade").textContent = diag.health.grade;

    // Benchmark card
    const bCard = $("#aiBenchmarkCard");
    if (diag.benchmark) {
      const b = diag.benchmark;
      const fmtDelta = (d, invertGood = true) => {
        const bad = invertGood ? d > 2 : d < -2;
        const good = invertGood ? d < -2 : d > 2;
        const cls = bad ? "badge-danger" : good ? "badge-ok" : "badge-muted";
        const sign = d > 0 ? "+" : "";
        return `<span class="badge ${cls}">${sign}${d} p.p. vs média</span>`;
      };
      bCard.style.display = "block";
      bCard.innerHTML = `
        <div class="card-title" style="margin-bottom:10px;">Benchmark Comparativo: Recorte Atual vs Média Global do Órgão</div>
        <div class="grid-3" style="margin-bottom:0;">
          <div class="detail-meta-box">
            <small>Taxa de Atraso</small>
            <strong>${b.scope_delayed_pct}%</strong> <span style="color:#64748b; font-size:12px;">(Órgão: ${b.global_delayed_pct}%)</span>
            <div style="margin-top:4px;">${fmtDelta(b.delta_delayed_pp, true)}</div>
          </div>
          <div class="detail-meta-box">
            <small>Taxa de Insucesso (Inter./Frust.)</small>
            <strong>${b.scope_failed_pct}%</strong> <span style="color:#64748b; font-size:12px;">(Órgão: ${b.global_failed_pct}%)</span>
            <div style="margin-top:4px;">${fmtDelta(b.delta_failed_pp, true)}</div>
          </div>
          <div class="detail-meta-box">
            <small>Taxa de Conclusão</small>
            <strong>${b.scope_completed_pct}%</strong> <span style="color:#64748b; font-size:12px;">(Órgão: ${b.global_completed_pct}%)</span>
            <div style="margin-top:4px;">${fmtDelta(b.delta_completed_pp, false)}</div>
          </div>
        </div>
      `;
    } else {
      bCard.style.display = "none";
    }

    // Gemini narrative
    const gCard = $("#aiGeminiNarrativeCard");
    if (diag.llm_narrative) {
      gCard.style.display = "block";
      gCard.innerHTML = `
        <div class="card-header">
          <div class="card-title" style="color:#1d4ed8;">✦ Parecer Executivo Generativo (Google Gemini)</div>
          <span class="badge badge-blue">${escapeHtml(diag.llm_model || "IA Generativa")}</span>
        </div>
        <div style="font-size:13px; line-height:1.6;">${simpleMarkdownToHtml(diag.llm_narrative)}</div>
      `;
    } else if (diag.llm_error) {
      gCard.style.display = "block";
      gCard.innerHTML = `<div style="color:#991b1b;"><strong>Aviso Gemini:</strong> ${escapeHtml(diag.llm_error)} (O diagnóstico analítico estruturado abaixo segue 100% ativo).</div>`;
    } else {
      gCard.style.display = "none";
    }

    // Diagnóstico nas 3 Fases (Interna, Externa, Gestão/Execução)
    $("#aiLifecycleGrid").innerHTML = (diag.lifecycle_phases || [])
      .map((ph) => {
        const crit = ph.critical_stage;
        const borderTop = ph.is_most_critical ? "3px solid #dc2626" : "3px solid #0f766e";
        const critHtml = crit
          ? `
            <div style="background:#fef2f2; border:1px solid #fecaca; border-radius:8px; padding:9px 11px; margin-bottom:10px;">
              <div style="font-size:10.5px; text-transform:uppercase; font-weight:700; color:#991b1b;">Etapa Mais Crítica da Fase</div>
              <div style="font-size:13px; font-weight:700; color:#0f172a; margin-top:2px;">${escapeHtml(crit.code)} — ${escapeHtml(crit.artifact)}</div>
              <div style="font-size:11.5px; color:#475569; margin-top:3px;">
                Resp.: <strong>${escapeHtml(crit.responsible)}</strong> ·
                <strong style="color:#dc2626;">${fmtInt(crit.delayed)} atrasos (${crit.delay_rate_pct}%)</strong> ·
                Média <strong>${crit.avg_delay_days} d.u.</strong>
              </div>
            </div>
          `
          : `
            <div style="background:#ecfdf5; border:1px solid #a7f3d0; border-radius:8px; padding:9px 11px; margin-bottom:10px; font-size:12px; color:#065f46;">
              Nenhum atraso registrado nesta fase para o recorte atual.
            </div>
          `;

        const stagesHtml = ph.delayed_stages && ph.delayed_stages.length
          ? ph.delayed_stages
              .map(
                (st) => `
                <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; padding:5px 0; border-bottom:1px dashed #e2e8f0; font-size:11.8px;">
                  <div style="min-width:0;">
                    <strong style="color:var(--sidebar-bg);">${escapeHtml(st.code)}</strong> ${escapeHtml(st.artifact)}
                    <div style="font-size:10.8px; color:#64748b;">${escapeHtml(st.responsible)}</div>
                  </div>
                  <div style="text-align:right; white-space:nowrap;">
                    <span class="badge badge-danger">${fmtInt(st.delayed)} (${st.delay_rate_pct}%)</span>
                    <div style="font-size:10.5px; color:#991b1b; font-weight:600;">${st.avg_delay_days} d.u. méd.</div>
                  </div>
                </div>
              `
              )
              .join("")
          : `<div style="font-size:12px; color:#64748b;">Sem etapas com atraso nesta fase (${fmtInt(ph.on_time)} em dia · ${fmtInt(ph.pending)} a fazer).</div>`;

        return `
          <div style="background:#f8fafc; border:1px solid var(--border-color); border-top:${borderTop}; border-radius:10px; padding:13px 14px; display:flex; flex-direction:column;">
            <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px; margin-bottom:8px;">
              <strong style="font-size:13.5px; color:var(--sidebar-bg);">${escapeHtml(ph.phase)}</strong>
              ${ph.is_most_critical ? `<span class="badge badge-danger">MAIS CRÍTICA</span>` : ""}
            </div>
            <div style="display:flex; gap:10px; flex-wrap:wrap; font-size:12px; margin-bottom:10px; color:var(--text-secondary);">
              <span>Atrasos: <strong style="color:#dc2626;">${fmtInt(ph.delayed)}</strong> (${ph.delay_rate_pct}%)</span>
              <span>Média: <strong>${ph.avg_delay_days} d.u.</strong></span>
              <span>Em dia: <strong style="color:#065f46;">${fmtInt(ph.on_time)}</strong></span>
            </div>
            ${critHtml}
            <div style="font-size:11px; text-transform:uppercase; font-weight:700; color:var(--text-muted); margin-bottom:4px;">Atrasos por Etapa na Fase</div>
            <div style="flex:1; max-height:240px; overflow-y:auto; padding-right:2px;">
              ${stagesHtml}
            </div>
          </div>
        `;
      })
      .join("");

    // Key Findings
    $("#aiFindingsList").innerHTML = diag.key_findings
      .map(
        (f) => `
        <div class="finding-card ${f.severity}">
          <div style="font-weight:700; margin-bottom:4px;">${escapeHtml(f.title)}</div>
          <div style="font-size:12.8px; color:var(--text-secondary);">${escapeHtml(f.detail)}</div>
        </div>
      `
      )
      .join("") || "<p style='color:#64748b'>Sem achados para este filtro.</p>";

    // Recommendations
    $("#aiRecsList").innerHTML = diag.recommendations
      .map((r) => {
        const pBadge = r.priority.startsWith("P1") ? "badge-danger" : r.priority.startsWith("P2") ? "badge-warn" : "badge-blue";
        return `
          <div class="rec-card">
            <div class="rec-header">
              <div>
                <span class="badge ${pBadge}">${escapeHtml(r.priority)}</span>
                <span class="badge badge-teal">${escapeHtml(r.category)}</span>
              </div>
              <span style="font-size:11.5px; color:var(--text-muted); font-weight:600;">Área-alvo: ${escapeHtml(r.target_area)}</span>
            </div>
            <div style="font-size:14px; font-weight:700; color:var(--sidebar-bg); margin-bottom:5px;">${escapeHtml(r.title)}</div>
            <div style="font-size:12px; color:#64748b; margin-bottom:6px;"><strong>Evidência:</strong> ${escapeHtml(r.evidence)}</div>
            <div style="font-size:12.8px; margin-bottom:6px;"><strong>Ação Recomendada:</strong> ${escapeHtml(r.action)}</div>
            <div style="font-size:12px; color:#065f46; background:#ecfdf5; padding:6px 9px; border-radius:6px;"><strong>Impacto Esperado:</strong> ${escapeHtml(r.expected_impact)}</div>
          </div>
        `;
      })
      .join("") || "<p style='color:#64748b'>Nenhuma recomendação crítica pendente.</p>";
  } finally {
    if (finishModal) await finishModal(false);
    setLoading(false);
  }
}

async function sendChatQuestion(questionText) {
  const q = (questionText || $("#chatInput").value || "").trim();
  if (!q) return;
  $("#chatInput").value = "";

  const box = $("#chatMessages");
  box.innerHTML += `<div class="chat-msg user">${escapeHtml(q)}</div>`;
  const thinkingId = `think-${Date.now()}`;
  box.innerHTML += `<div class="chat-msg bot" id="${thinkingId}">Analisando dados filtrados...</div>`;
  box.scrollTop = box.scrollHeight;

  try {
    const apiKey = $("#geminiKeyInput").value.trim() || sessionStorage.getItem("gemini_api_key") || "";
    const res = await apiPost("/api/ai/chat", {
      question: q,
      ...state.filters,
      api_key: apiKey || null,
    });
    const el = document.getElementById(thinkingId);
    if (el) {
      el.innerHTML =
        simpleMarkdownToHtml(res.answer) +
        `<div style="margin-top:6px; font-size:10.5px; color:#64748b;">Motor: ${escapeHtml(res.engine)}</div>`;
    }
  } catch (err) {
    const el = document.getElementById(thinkingId);
    if (el) el.textContent = "Erro ao consultar o assistente: " + err.message;
  }
  box.scrollTop = box.scrollHeight;
}

/* ============================================================================
   EVENT LISTENERS & INITIALIZATION
   ============================================================================ */
function wireEvents() {
  // Navigation Tabs
  $$("#mainTabs .nav-tab").forEach((btn) => {
    btn.addEventListener("click", async () => {
      $$("#mainTabs .nav-tab").forEach((b) => b.classList.remove("active"));
      $$(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      state.activeTab = btn.dataset.tab;
      document.getElementById(`tab-${state.activeTab}`).classList.add("active");

      setLoading(true);
      try {
        if (state.activeTab === "details") await loadContractsTable();
        if (state.activeTab === "bottlenecks") await loadBottlenecks();
        if (state.activeTab === "process") await loadProcessMap();
        if (state.activeTab === "docs") await loadDocumentation();
        if (state.activeTab === "ai") await loadAIDiagnosis(false);
      } finally {
        setLoading(false);
      }
    });
  });

  $("#btnJumpAi").addEventListener("click", () => {
    document.querySelector('#mainTabs .nav-tab[data-tab="ai"]').click();
  });

  // Sidebar Filter Selects (todos correlacionados bidirecionalmente via /api/meta)
  const bindSelect = (elId, key) => {
    $(elId).addEventListener("change", async (e) => {
      state.filters[key] = e.target.value;
      state.tablePage = 1;
      await loadMeta(true);
      await refreshAllViews();
    });
  };
  bindSelect("#fPlan", "plan");
  bindSelect("#fDemandante", "demandante");
  bindSelect("#fModalidade", "modalidade");
  bindSelect("#fCategoria", "categoria");
  bindSelect("#fStatus", "status");
  bindSelect("#fCumprimento", "cumprimento");
  bindSelect("#fDeadline", "deadline_ym");
  bindSelect("#fRisco", "risco");

  // Search debounce (correlaciona todos os selects ao digitar SEI/objeto/observação)
  let searchTimer = null;
  $("#fSearch").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(async () => {
      state.filters.search = e.target.value;
      state.tablePage = 1;
      await loadMeta(true);
      await refreshAllViews();
    }, 280);
  });

  // Consolidar por protocolo SEI toggle
  const dedupeEl = $("#fDedupeSei");
  if (dedupeEl) {
    dedupeEl.addEventListener("change", async (e) => {
      state.filters.dedupe_sei = e.target.checked;
      state.tablePage = 1;
      await loadMeta(true);
      await refreshAllViews();
    });
  }

  // Clear filters
  $("#btnClearFilters").addEventListener("click", async () => {
    state.filters = {
      plan: "Todos",
      demandante: "Todos",
      modalidade: "Todos",
      categoria: "Todos",
      status: "Todos",
      cumprimento: "Todos",
      deadline_ym: "Todos",
      risco: "Todos",
      search: "",
      dedupe_sei: true,
    };
    $("#fSearch").value = "";
    if ($("#fDedupeSei")) $("#fDedupeSei").checked = true;
    state.tablePage = 1;
    await loadMeta(false);
    await refreshAllViews();
  });

  // Metric toggle (Count vs Value)
  $$("#metricToggle button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#metricToggle button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.overviewMetric = btn.dataset.metric;
      if (state.cache.overview) renderRankings(state.cache.overview);
    });
  });

  // Lead Time group toggle
  $$("#ltGroupToggle button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#ltGroupToggle button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.ltGroup = btn.dataset.lt;
      if (state.cache.bottlenecks) renderLeadTimeChart(state.cache.bottlenecks);
    });
  });

  // Stage matrix sort toggle
  $$("#stageSortToggle button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#stageSortToggle button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.stageSort = btn.dataset.sort;
      delete state.tableSorts["stageMatrixTable"];
      if (state.cache.bottlenecks) renderStageMatrix(state.cache.bottlenecks);
    });
  });

  // Generic sortable headers across all tables (Prazos & Gargalos, Mal Sucedidas, Documentação & Simulador)
  bindGenericTableSort("wipTable", () => state.cache.bottlenecks && renderWipTable(state.cache.bottlenecks));
  bindGenericTableSort("respMatrixTable", () => state.cache.bottlenecks && renderRespMatrix(state.cache.bottlenecks));
  bindGenericTableSort("stageMatrixTable", () => state.cache.bottlenecks && renderStageMatrix(state.cache.bottlenecks));
  bindGenericTableSort("failDemandanteTable", () => state.cache.failures && renderFailures(state.cache.failures));
  bindGenericTableSort("failModalidadeTable", () => state.cache.failures && renderFailures(state.cache.failures));
  bindGenericTableSort("failItemsTable", () => state.cache.failures && renderFailures(state.cache.failures));
  bindGenericTableSort("docStepsTable", () => state.cache.docs && renderDocStepsTable(state.cache.docs));
  bindGenericTableSort("simTable", () => state.cache.sim && renderSimTable(state.cache.sim));

  // Critical processes sub-filter toggle
  $$("#criticalFilterToggle button").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#criticalFilterToggle button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.criticalFilter = btn.dataset.cfilter;
      if (state.cache.critical) renderCriticalProcesses(state.cache.critical);
    });
  });

  // Critical processes sortable headers + controls
  bindGenericTableSort("criticalTable", () => state.cache.critical && renderCriticalProcesses(state.cache.critical));
  bindGenericTableSort("critDemandanteTable", () => state.cache.critical && renderCriticalUnitMatrices(state.cache.critical));
  bindGenericTableSort("critRespTable", () => state.cache.critical && renderCriticalUnitMatrices(state.cache.critical));

  $("#critIncludeCompleted").addEventListener("change", async (e) => {
    state.criticalIncludeCompleted = e.target.checked;
    await refreshAllViews();
  });
  $("#btnToggleMethodology").addEventListener("click", () => {
    const p = $("#criticalMethodologyPanel");
    p.style.display = p.style.display === "none" ? "block" : "none";
  });
  $("#btnExportCriticalCsv").addEventListener("click", exportCriticalCsv);

  // Table sortable headers
  $$("#contractsTable thead th.sortable").forEach((th) => {
    th.addEventListener("click", async () => {
      const col = th.dataset.sort;
      if (state.tableSort.by === col) {
        state.tableSort.dir = state.tableSort.dir === "asc" ? "desc" : "asc";
      } else {
        state.tableSort.by = col;
        state.tableSort.dir = col === "valor_anual" || col === "evolucao" ? "desc" : "asc";
      }
      state.tablePage = 1;
      setLoading(true);
      await loadContractsTable();
      setLoading(false);
    });
  });

  // Documentation & Simulator controls
  $("#docPlanSelect").addEventListener("change", async (e) => {
    state.docPlan = e.target.value;
    state.docModality = null;
    await loadDocumentation();
  });
  $("#docModSelect").addEventListener("change", async (e) => {
    state.docModality = e.target.value;
    await loadDocumentation();
  });
  $("#btnRunSim").addEventListener("click", runSimulator);

  // Bizagi BPMN Process Map controls
  $("#procPlanSelect").addEventListener("change", async (e) => {
    state.procPlan = e.target.value;
    state.procModality = null;
    await loadProcessMap();
  });
  $("#procModSelect").addEventListener("change", async (e) => {
    state.procModality = e.target.value;
    await loadProcessMap();
  });
  $("#procHighlightToggle").addEventListener("change", (e) => {
    state.bpmnHighlight = e.target.checked;
    if (state.cache.process) renderBizagiBpmn(state.cache.process);
  });
  $("#btnBpmnZoomIn").addEventListener("click", () => {
    state.bpmnZoom = Math.min(1.6, +(state.bpmnZoom + 0.15).toFixed(2));
    applyBpmnZoom();
  });
  $("#btnBpmnZoomOut").addEventListener("click", () => {
    state.bpmnZoom = Math.max(0.45, +(state.bpmnZoom - 0.15).toFixed(2));
    applyBpmnZoom();
  });
  $("#btnBpmnZoomReset").addEventListener("click", () => {
    state.bpmnZoom = 1.0;
    applyBpmnZoom();
  });
  $("#btnExportBpmnSvg").addEventListener("click", exportBpmnSvg);

  // Drag-to-pan on BPMN viewport (sticky lanes handled natively by CSS)
  const vp = $("#bpmnViewport");
  let isDown = false, startX = 0, startY = 0, scrollL = 0, scrollT = 0;
  vp.addEventListener("mousedown", (e) => {
    if (e.target.closest(".bpmn-node")) return;
    isDown = true;
    vp.classList.add("dragging");
    startX = e.pageX - vp.offsetLeft;
    startY = e.pageY - vp.offsetTop;
    scrollL = vp.scrollLeft;
    scrollT = vp.scrollTop;
  });
  window.addEventListener("mouseup", () => {
    isDown = false;
    vp.classList.remove("dragging");
  });
  vp.addEventListener("mousemove", (e) => {
    if (!isDown) return;
    e.preventDefault();
    const x = e.pageX - vp.offsetLeft;
    const y = e.pageY - vp.offsetTop;
    vp.scrollLeft = scrollL - (x - startX);
    vp.scrollTop = scrollT - (y - startY);
  });

  // AI & Chat
  const savedKey = sessionStorage.getItem("gemini_api_key");
  if (savedKey) $("#geminiKeyInput").value = savedKey;

  $("#btnRunGemini").addEventListener("click", () => loadAIDiagnosis(true));
  $("#btnSendChat").addEventListener("click", () => sendChatQuestion());
  $("#chatInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendChatQuestion();
  });
  $$(".quick-prompt-btn").forEach((b) => {
    b.addEventListener("click", () => sendChatQuestion(b.dataset.q));
  });

  // Export CSV
  $("#btnExportCsv").addEventListener("click", () => {
    const qs = buildQueryParams();
    window.location.href = `/api/export/csv?${qs}`;
  });

  // Drawer close on backdrop click
  $("#detailDrawerBackdrop").addEventListener("click", (e) => {
    if (e.target.id === "detailDrawerBackdrop") closeContractDrawer();
  });

  // Rename label modal
  const closeRename = () => $("#renameModalBackdrop").classList.remove("open");
  $("#btnCloseRename").addEventListener("click", closeRename);
  $("#btnCancelRename").addEventListener("click", closeRename);
  $("#btnConfirmRename").addEventListener("click", submitRenamePlan);
  $("#renameLabelInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitRenamePlan();
    if (e.key === "Escape") closeRename();
  });
  $("#renameModalBackdrop").addEventListener("click", (e) => {
    if (e.target.id === "renameModalBackdrop") closeRename();
  });

  // Upload modal with staged progress tracking
  const setUploadStage = (idx, pct, statusText, isError = false) => {
    $("#uploadProgFill").style.width = `${pct}%`;
    $("#uploadProgPercent").textContent = `${pct}%`;
    $("#uploadProgStatus").textContent = statusText;
    $$("#uploadStepsList .ai-step-item").forEach((el, i) => {
      el.classList.remove("active", "done");
      const icon = el.querySelector(".ai-step-icon");
      if (i < idx) {
        el.classList.add("done");
        icon.textContent = "✓";
      } else if (i === idx) {
        el.classList.add(isError ? "active" : "active");
        icon.textContent = isError ? "✕" : "◌";
      } else {
        icon.textContent = "○";
      }
    });
  };

  const resetUploadModal = () => {
    $("#uploadFormArea").style.display = "block";
    $("#uploadProgressArea").style.display = "none";
    $("#uploadStatusMsg").innerHTML = "";
    $("#btnConfirmUpload").disabled = false;
    $("#btnConfirmUpload").style.display = "inline-flex";
  };

  const closeUpload = () => {
    $("#uploadModalBackdrop").classList.remove("open");
    resetUploadModal();
  };

  $("#btnOpenUpload").addEventListener("click", () => {
    resetUploadModal();
    $("#uploadModalBackdrop").classList.add("open");
  });
  $("#btnCloseUpload").addEventListener("click", closeUpload);
  $("#btnCancelUpload").addEventListener("click", closeUpload);

  $("#btnConfirmUpload").addEventListener("click", async () => {
    const file = $("#uploadFileInput").files[0];
    if (!file) {
      $("#uploadStatusMsg").innerHTML = `<span style="color:#dc2626">Selecione um arquivo .xlsx primeiro.</span>`;
      return;
    }

    const fd = new FormData();
    fd.append("file", file);
    const lbl = $("#uploadPlanLabel").value.trim();
    if (lbl) fd.append("plan_label", lbl);
    fd.append("strict", $("#uploadStrictCheck").checked ? "true" : "false");

    $("#uploadFormArea").style.display = "none";
    $("#uploadProgressArea").style.display = "block";
    $("#uploadProgTitle").textContent = "Importando planilha Excel...";
    $("#uploadProgFile").textContent = `${file.name} (${(file.size / (1024 * 1024)).toFixed(2)} MB)`;
    $("#uploadStatusMsg").innerHTML = "";
    $("#btnConfirmUpload").disabled = true;
    setUploadStage(0, 8, "Enviando arquivo ao servidor...");

    let serverTimers = [];
    const clearTimers = () => { serverTimers.forEach(clearTimeout); serverTimers = []; };

    try {
      const data = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/upload", true);
        xhr.timeout = 120000; // 120s timeout para planilhas grandes no Render

        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable) {
            const upPct = Math.min(35, Math.max(8, Math.round((ev.loaded / ev.total) * 35)));
            setUploadStage(0, upPct, `Enviando arquivo (${Math.round((ev.loaded / ev.total) * 100)}%)...`);
          }
        };

        xhr.upload.onload = () => {
          setUploadStage(1, 45, "Arquivo enviado! Detectando layout e lendo abas...");
          serverTimers.push(setTimeout(() => setUploadStage(1, 62, "Extraindo contratações, entregas e datas..."), 1800));
          serverTimers.push(setTimeout(() => setUploadStage(2, 78, "Validando qualidade dos dados (prazos, riscos, valores)..."), 4200));
        };

        xhr.onload = () => {
          clearTimers();
          let parsed = null;
          try {
            parsed = JSON.parse(xhr.responseText || "{}");
          } catch (_) {
            parsed = { detail: `Resposta inválida do servidor (HTTP ${xhr.status}).` };
          }
          if (xhr.status >= 200 && xhr.status < 300) {
            resolve(parsed);
          } else {
            reject(new Error(parsed.detail || `Erro HTTP ${xhr.status} ao importar planilha.`));
          }
        };

        xhr.onerror = () => {
          clearTimers();
          reject(new Error("Falha de conexão com o servidor durante o envio. Tente novamente."));
        };

        xhr.ontimeout = () => {
          clearTimers();
          reject(new Error("Tempo limite excedido (120s). A planilha pode estar muito grande para o plano gratuito do servidor."));
        };

        xhr.send(fd);
      });

      setUploadStage(3, 90, "Indexando base e atualizando dashboards...");
      await loadMeta(false);
      await refreshAllViews();

      // Concluído 100%
      $$("#uploadStepsList .ai-step-item").forEach((el) => {
        el.classList.remove("active");
        el.classList.add("done");
        el.querySelector(".ai-step-icon").textContent = "✓";
      });
      $("#uploadProgFill").style.width = "100%";
      $("#uploadProgPercent").textContent = "100%";
      $("#uploadProgTitle").textContent = "Importação concluída!";
      $("#uploadProgStatus").textContent = `${data.contracts_loaded} contratações carregadas em "${data.plan}".`;

      const val = data.validation;
      const warnHtml = val && val.has_warnings
        ? `<div style="margin-top:8px; padding:8px 10px; background:#fffbeb; border:1px solid #fde68a; border-radius:6px; color:#92400e; font-size:11.8px;">
             <strong>Alertas de qualidade encontrados:</strong><br>• ${val.issues.map(escapeHtml).join("<br>• ")}
           </div>`
        : "";
      $("#uploadStatusMsg").innerHTML = `<div style="color:#065f46; font-weight:600;">✓ Planilha "${escapeHtml(data.plan)}" integrada com sucesso (${data.contracts_loaded} processos).</div>${warnHtml}`;
      $("#btnConfirmUpload").style.display = "none";
    } catch (err) {
      clearTimers();
      $("#uploadProgTitle").textContent = "Não foi possível concluir a importação";
      $("#uploadProgStatus").textContent = "Ocorreu um erro durante o processamento.";
      $("#uploadStatusMsg").innerHTML = `<div style="padding:9px 11px; background:#fef2f2; border:1px solid #fecaca; border-radius:6px; color:#991b1b;"><strong>Erro:</strong> ${escapeHtml(err.message)}</div>`;
      $("#btnConfirmUpload").disabled = false;
      $("#uploadFormArea").style.display = "block";
    }
  });
}

(async function init() {
  wireEvents();
  setLoading(true);
  try {
    await loadMeta(false);
    await refreshAllViews();
  } finally {
    setLoading(false);
  }
})();
