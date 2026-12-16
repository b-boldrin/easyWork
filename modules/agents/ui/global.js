// Agentes no canvas: bloco compacto com as execucoes recentes.
//
// A extensao registra o bloco "agents" em window.__easyworkCanvasExt. O canvas
// desenha o cabecalho e a borda; aqui fica apenas o corpo, montado com os
// helpers de /web/ui.js e atualizado no lugar a cada 5s.

import { h, api as request, ago, pill } from "/web/ui.js";

const API = "/api/m/agents";
const CSS_HREF = "/modules/agents/ui/global.css";
const POLL_MS = 5000;

const STATUS = {
  running: { label: "rodando", tone: "accent" },
  done: { label: "concluído", tone: "ok" },
  error: { label: "erro", tone: "bad" },
  stopped: { label: "parado", tone: "" },
};

function ensureCss() {
  if (document.querySelector('link[data-ew-css="agents-widget"]')) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  link.dataset.ewCss = "agents-widget";
  document.head.append(link);
}

function errorText(err) {
  if (err && typeof err.message === "string" && err.message) return err.message;
  return "Não foi possível carregar as execuções.";
}

function extractRuns(data) {
  const list = Array.isArray(data) ? data
    : data && Array.isArray(data.runs) ? data.runs : [];
  return list.filter((run) => run && typeof run === "object" && typeof run.id === "string");
}

function statusKey(run) {
  return String((run && run.status) || "").toLowerCase();
}

function statusInfo(run) {
  const key = statusKey(run);
  if (STATUS[key]) return { key, ...STATUS[key] };
  return { key: key || "stopped", label: key || "parado", tone: "" };
}

function stampMs(value) {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value > 1e12 ? value : value * 1000;
  }
  if (typeof value === "string" && value) {
    const ms = Date.parse(value);
    return Number.isFinite(ms) ? ms : 0;
  }
  return 0;
}

function relTime(value) {
  const ms = stampMs(value);
  if (!ms) return "";
  return ago(new Date(ms).toISOString());
}

function issueLabel(run) {
  const issue = run && run.issue;
  if (!issue || typeof issue !== "object") return "Sem issue";
  const repo = issue.repo ? String(issue.repo) : "";
  const number = issue.number != null && issue.number !== "" ? String(issue.number) : "";
  if (repo && number) return `${repo}#${number}`;
  if (repo) return repo;
  if (number) return `#${number}`;
  return "Sem issue";
}

function issueTitle(run) {
  return run && run.issue && typeof run.issue.title === "string" ? run.issue.title : "";
}

function agentLabel(run) {
  const name = (run && run.agent_name) || (run && run.agent) || "";
  return String(name || "agente");
}

function sortRuns(runs) {
  const active = (run) => statusKey(run) === "running";
  return runs.slice().sort((a, b) => {
    const diff = Number(active(b)) - Number(active(a));
    if (diff) return diff;
    return stampMs(b.updated_at || b.created_at) - stampMs(a.updated_at || a.created_at);
  });
}

function build(element, api) {
  ensureCss();

  let alive = true;
  let loaded = false;
  let loading = false;
  let error = null;
  let runs = [];
  let timer = 0;
  let inFlight = false;
  let order = "";
  const rows = new Map();

  // -- cabecalho -----------------------------------------------------------

  const count = h("span", { class: "ag-count", "aria-live": "polite" });
  const refreshBtn = h("button", {
    class: "ag-btn ag-refresh",
    type: "button",
    title: "Atualizar agora",
    "aria-label": "Atualizar execuções",
    onclick: (e) => {
      e.preventDefault();
      e.stopPropagation();
      load(true);
    },
  }, "Atualizar");
  const head = h("div", { class: "ag-head" },
    h("div", { class: "ag-headline" },
      h("span", { class: "ag-title" }, "Agentes"),
      count),
    h("div", { class: "ag-actions" },
      refreshBtn,
      h("a", {
        class: "ag-open",
        href: "/agents",
        "data-link": "",
        title: "Abrir Agentes",
      }, "Abrir Agentes")));

  // -- estados -------------------------------------------------------------

  const loadingBox = h("div", { class: "ag-note ag-loading" }, "Carregando execuções…");
  const emptyBox = h("div", { class: "ag-note ag-empty" },
    h("p", null, "Nenhuma execução ainda."),
    h("a", { class: "ag-link", href: "/agents", "data-link": "" }, "Ir para Agentes"));
  const errorTextEl = h("p", { class: "ag-error-text" });
  const retryBtn = h("button", {
    class: "ag-btn ag-retry",
    type: "button",
    onclick: (e) => {
      e.preventDefault();
      e.stopPropagation();
      load(true);
    },
  }, "Tentar de novo");
  const errorBox = h("div", { class: "ag-note ag-error", role: "alert" }, errorTextEl, retryBtn);
  const staleRetry = h("button", {
    class: "ag-link ag-stale-retry",
    type: "button",
    onclick: (e) => {
      e.preventDefault();
      e.stopPropagation();
      load(true);
    },
  }, "Tentar de novo");
  const stale = h("div", { class: "ag-stale", role: "status" },
    h("span", null, "Sem conexão. Mostrando a última atualização."),
    staleRetry);
  const list = h("div", { class: "ag-list", role: "list" });
  const body = h("div", { class: "ag-body" }, stale, list, loadingBox, emptyBox, errorBox);
  const root = h("div", {
    class: "cv-ext-agents ag-root",
    role: "region",
    "aria-label": "Agentes",
  }, head, body);

  // -- linhas --------------------------------------------------------------

  function makeRow(run) {
    const statusPill = pill(statusInfo(run).label, statusInfo(run).tone);
    statusPill.classList.add("ag-pill");
    const issue = h("span", { class: "ag-issue" });
    const meta = h("span", { class: "ag-meta" });
    const main = h("div", { class: "ag-main" }, issue, meta);
    const rootRow = h("a", {
      class: "ag-row",
      href: `/agents?run=${encodeURIComponent(run.id)}`,
      "data-link": "",
      role: "listitem",
    }, statusPill, main);
    return { root: rootRow, issue, meta, statusPill, run };
  }

  function updateRow(row, run) {
    row.run = run;
    const info = statusInfo(run);
    const label = issueLabel(run);
    const title = issueTitle(run);
    const agent = agentLabel(run);
    const rel = relTime(run.updated_at || run.created_at);
    const metaParts = [agent];
    if (rel) metaParts.push(`há ${rel}`);

    row.issue.textContent = label;
    row.issue.title = title ? `${label} · ${title}` : label;
    row.meta.textContent = metaParts.join(" · ");
    row.statusPill.textContent = info.label;
    row.statusPill.className = `pill ag-pill ${info.tone}`.trim();
    row.statusPill.title = `Status: ${info.label}`;
    row.root.href = `/agents?run=${encodeURIComponent(run.id)}`;
    row.root.title = title ? `${label} — ${title}` : label;
    row.root.classList.toggle("is-running", info.key === "running");
    row.root.dataset.status = info.key;
  }

  function syncRows() {
    const seen = new Set();
    for (const run of runs) {
      seen.add(run.id);
      let row = rows.get(run.id);
      if (!row) {
        row = makeRow(run);
        rows.set(run.id, row);
      }
      updateRow(row, run);
    }
    for (const [id, row] of [...rows]) {
      if (seen.has(id)) continue;
      row.root.remove();
      rows.delete(id);
    }
    const nextOrder = runs.map((run) => run.id).join("|");
    if (nextOrder !== order) {
      order = nextOrder;
      list.replaceChildren(...runs.map((run) => rows.get(run.id).root));
    }
  }

  function renderState() {
    const hasRuns = runs.length > 0;
    const showError = !hasRuns && !!error;
    const showEmpty = !hasRuns && !error && loaded;
    const showLoading = !hasRuns && !error && !loaded;
    list.hidden = !hasRuns;
    errorBox.hidden = !showError;
    emptyBox.hidden = !showEmpty;
    loadingBox.hidden = !showLoading;
    stale.hidden = !(hasRuns && !!error);
    if (showError) errorTextEl.textContent = errorText(error);
    count.textContent = hasRuns
      ? `${runs.length} ${runs.length === 1 ? "execução" : "execuções"}`
      : "";
  }

  // -- carga / refresh -----------------------------------------------------

  function clearTimer() {
    if (!timer) return;
    clearTimeout(timer);
    timer = 0;
  }

  function schedule() {
    clearTimer();
    if (!alive) return;
    timer = setTimeout(tick, POLL_MS);
  }

  function tick() {
    timer = 0;
    if (!alive) return;
    // Aba oculta ou bloco fora do DOM: mantem a batida, mas nao consulta.
    if (!root.isConnected || (typeof document !== "undefined" && document.visibilityState === "hidden")) {
      schedule();
      return;
    }
    load(false);
  }

  async function load(manual = false) {
    if (!alive) return;
    if (inFlight) {
      if (manual) schedule();
      return;
    }
    inFlight = true;
    refreshBtn.disabled = true;
    if (manual) error = null;
    if (!loaded) {
      loading = true;
      renderState();
    }
    try {
      const data = await request(`${API}/runs?limit=8`);
      if (!alive) return;
      runs = sortRuns(extractRuns(data));
      loaded = true;
      loading = false;
      error = null;
      syncRows();
    } catch (err) {
      if (!alive) return;
      error = err;
      loading = false;
      loaded = true;
    } finally {
      if (alive) {
        inFlight = false;
        refreshBtn.disabled = false;
        renderState();
        schedule();
      }
    }
  }

  function onVisibility() {
    if (!alive || typeof document === "undefined") return;
    if (document.visibilityState === "hidden") {
      clearTimer();
      return;
    }
    if (!root.isConnected || inFlight) {
      schedule();
      return;
    }
    load(false);
  }

  root.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    api.select();
  });
  root.addEventListener("keydown", (e) => e.stopPropagation());
  root.addEventListener("wheel", (e) => e.stopPropagation(), { passive: true });
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", onVisibility);
  }

  api.onCleanup(() => {
    alive = false;
    inFlight = false;
    clearTimer();
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibility);
    }
    rows.clear();
    runs = [];
  });

  renderState();
  load(false);

  return root;
}

function normalize() {
  return {};
}

window.__easyworkCanvasExt = window.__easyworkCanvasExt || {};
window.__easyworkCanvasExt["agents"] = {
  label: "Agentes",
  group: "Agentes",
  color: "#f2c94c",
  icon: "select",
  w: 460,
  h: 360,
  defaults: () => ({}),
  normalize,
  build,
  inspector: () => null,
  onRemove: () => {},
};
