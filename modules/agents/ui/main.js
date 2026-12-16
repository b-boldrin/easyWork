// Agentes e Issues: gerencia issues do GitHub, execuções nativas de agentes
// locais (PTY + terminal xterm embutido), repositórios base (LOCAL/HML) e
// sessões. Toda a UI é construída via DOM, sem HTML bruto.

import { ago, copyText, fill, h, pill } from "/web/ui.js";

const CSS_HREF = "/modules/agents/ui/main.css";
const VENDOR = "/modules/agents/ui/vendor/";
const XTERM_JS = `${VENDOR}xterm.js`;
const XTERM_CSS = `${VENDOR}xterm.css`;
const FIT_JS = `${VENDOR}xterm-addon-fit.js`;

const TABS = ["issues", "runs", "repos", "sessions"];
const TAB_ITEMS = [
  ["issues", "Issues"],
  ["runs", "Execuções"],
  ["repos", "Repositórios"],
  ["sessions", "Sessões"],
];

const RUN_LIST_POLL_MS = 3000;
const RUN_DETAIL_POLL_MS = 1500;
const SESSIONS_POLL_MS = 3000;
const ISSUE_SEARCH_DEBOUNCE_MS = 350;
const RESIZE_DEBOUNCE_MS = 150;
const NEAR_BOTTOM = 48;

const ISSUE_SCOPES = [
  ["mine", "Minhas"],
  ["assigned", "Atribuídas"],
  ["all", "Todas"],
];
const ISSUE_STATES = [
  ["open", "Abertas"],
  ["closed", "Fechadas"],
  ["all", "Todas"],
];

const TERM_OPTIONS = {
  cursorBlink: true,
  fontFamily: "ui-monospace, SF Mono, Menlo, monospace",
  fontSize: 12.5,
  scrollback: 3000,
  theme: {
    background: "#07090d",
    foreground: "#e6edf3",
    cursor: "#6fcf97",
    cursorAccent: "#07090d",
    selectionBackground: "#6fcf9747",
    black: "#2f343d",
    red: "#f06a6a",
    green: "#6fcf97",
    yellow: "#e5c07b",
    blue: "#61afef",
    magenta: "#c678dd",
    cyan: "#56b6c2",
    white: "#d7dae0",
    brightBlack: "#5c6370",
    brightRed: "#ff8b8b",
    brightGreen: "#89e0b3",
    brightYellow: "#f2d49b",
    brightBlue: "#8cc4f5",
    brightMagenta: "#dba4e8",
    brightCyan: "#7fd4de",
    brightWhite: "#f4f6fa",
  },
};

let activeStop = null;
let vendorPromise = null;

function ensureCss() {
  if (document.querySelector('link[data-ew-css="agents"]')) return;
  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  link.dataset.ewCss = "agents";
  document.head.append(link);
}

function errMsg(err) {
  if (err == null) return "Erro desconhecido.";
  if (typeof err === "string") return err;
  if (err.message) return String(err.message);
  if (err.error && err.error.message) return String(err.error.message);
  return String(err);
}

function timeAgo(value) {
  if (!value) return "";
  const t = Date.parse(value);
  if (!Number.isFinite(t)) return "";
  try { return ago(value); } catch { return ""; }
}

function formatDateTime(value) {
  if (!value) return "—";
  const t = Date.parse(value);
  if (!Number.isFinite(t)) return String(value);
  try {
    return new Date(t).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
  } catch {
    return String(value);
  }
}

function isNearBottom(el) {
  if (!el) return true;
  const gap = el.scrollHeight - el.scrollTop - el.clientHeight;
  return !Number.isFinite(gap) || gap < NEAR_BOTTOM;
}

function makeSelect(options, value, props = {}) {
  const sel = h("select", props || {});
  for (const opt of options || []) {
    let rawVal;
    let rawLabel;
    if (Array.isArray(opt)) {
      rawVal = opt[0];
      rawLabel = opt[1];
    } else {
      const o = opt || {};
      rawVal = o.value;
      rawLabel = o.label;
    }
    const val = rawVal == null ? "" : String(rawVal);
    sel.append(h("option", { value: val }, rawLabel == null ? val : String(rawLabel)));
  }
  const target = value == null ? "" : String(value);
  let has = false;
  for (const opt of [...sel.options]) if (opt.value === target) { has = true; break; }
  if (has) sel.value = target;
  else if (sel.options.length) sel.value = sel.options[0].value;
  return sel;
}

function runStatusInfo(status) {
  switch (String(status || "")) {
    case "running": return { label: "rodando", tone: "accent" };
    case "done": return { label: "concluído", tone: "ok" };
    case "error": return { label: "erro", tone: "bad" };
    case "stopped": return { label: "parado", tone: "" };
    default: return { label: status ? String(status) : "desconhecido", tone: "" };
  }
}

function runStateInfo(stateValue) {
  const raw = String(stateValue || "");
  const key = raw.toLowerCase();
  if (key === "working" || key === "running" || key === "active") return { label: "trabalhando", tone: "accent" };
  if (key === "waiting" || key === "waiting_user" || key === "awaiting" || key === "awaiting_user"
    || key === "awaiting_confirmation" || key === "waiting_confirmation" || key === "waiting_approval"
    || key === "needs_input" || key === "blocked") {
    return { label: "aguardando você", tone: "warn" };
  }
  if (key === "done" || key === "completed" || key === "finished") return { label: "concluído", tone: "ok" };
  if (key === "stopped" || key === "idle") return { label: "parado", tone: "" };
  if (key === "error" || key === "failed") return { label: "erro", tone: "bad" };
  return { label: raw, tone: "" };
}

function issueRefOf(run) {
  const issue = run && run.issue ? run.issue : {};
  const repo = issue.repo ? String(issue.repo) : "";
  const num = issue.number != null ? issue.number : "";
  if (!repo && num === "") return "issue";
  return `${repo}#${num}`;
}

function sortedRunsFrom(items) {
  const list = Array.isArray(items) ? items.filter(Boolean) : [];
  return list.slice().sort((a, b) => {
    const aa = a.status === "running" ? 1 : 0;
    const bb = b.status === "running" ? 1 : 0;
    if (aa !== bb) return bb - aa;
    const ta = Date.parse(a.updated_at || a.created_at || "") || 0;
    const tb = Date.parse(b.updated_at || b.created_at || "") || 0;
    return tb - ta;
  });
}

function errorBox(err, onRetry) {
  return h("div", { class: "notice bad ag-error" },
    h("h3", null, "Não deu certo"),
    h("p", { class: "muted" }, errMsg(err)),
    h("button", { type: "button", onclick: onRetry }, "Tentar de novo"));
}

function trapFocus(event, root) {
  const items = [...root.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )];
  if (!items.length) { event.preventDefault(); return; }
  const first = items[0];
  const last = items[items.length - 1];
  const current = document.activeElement;
  if (event.shiftKey) {
    if (current === first || !root.contains(current)) { event.preventDefault(); last.focus(); }
  } else if (current === last || !root.contains(current)) {
    event.preventDefault();
    first.focus();
  }
}

// --- assets vendorizados do xterm -------------------------------------------

function ensureVendorCss() {
  const selector = `link[data-ew-vendor="agents"][href="${XTERM_CSS}"]`;
  if (document.querySelector(selector)) return Promise.resolve();
  return new Promise((resolve) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = XTERM_CSS;
    link.dataset.ewVendor = "agents";
    link.addEventListener("load", resolve, { once: true });
    link.addEventListener("error", resolve, { once: true });
    document.head.append(link);
  });
}

function loadVendorScript(url, isReady) {
  if (isReady()) return Promise.resolve();
  const existing = [...document.querySelectorAll('script[data-ew-vendor="agents"]')]
    .find((node) => node.getAttribute("src") === url);
  if (existing) {
    if (existing.dataset.ewLoaded === "1") return Promise.resolve();
    return new Promise((resolve, reject) => {
      const done = () => {
        existing.removeEventListener("load", done);
        existing.removeEventListener("error", fail);
        resolve();
      };
      const fail = () => {
        existing.removeEventListener("load", done);
        existing.removeEventListener("error", fail);
        reject(new Error(`Falha ao carregar ${url}`));
      };
      existing.addEventListener("load", done);
      existing.addEventListener("error", fail);
    });
  }
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = url;
    script.async = true;
    script.dataset.ewVendor = "agents";
    script.addEventListener("load", () => {
      script.dataset.ewLoaded = "1";
      resolve();
    });
    script.addEventListener("error", () => reject(new Error(`Falha ao carregar ${url}`)));
    document.head.append(script);
  });
}

function ensureVendor() {
  ensureCss();
  if (window.Terminal && window.FitAddon && window.FitAddon.FitAddon) {
    ensureVendorCss();
    return Promise.resolve();
  }
  if (vendorPromise) return vendorPromise;
  const cssReady = ensureVendorCss();
  vendorPromise = Promise.all([cssReady, loadVendorScript(XTERM_JS, () => !!window.Terminal)])
    .then(() => loadVendorScript(FIT_JS, () => !!(window.FitAddon && window.FitAddon.FitAddon)))
    .then(() => {
      if (!window.Terminal) throw new Error("xterm.js não carregou.");
      if (!window.FitAddon || !window.FitAddon.FitAddon) throw new Error("addon-fit não carregou.");
    })
    .catch((err) => {
      vendorPromise = null;
      throw err;
    });
  return vendorPromise;
}

export async function mount(el, ctx) {
  if (activeStop) {
    const previous = activeStop;
    activeStop = null;
    try { previous(); } catch { /* limpeza da montagem anterior */ }
  }
  ensureCss();
  if (el.classList) el.classList.add("ag-page");

  let alive = true;
  let issueDebounceTimer = null;
  let runListTimer = null;
  let runDetailTimer = null;
  let sessionsTimer = null;
  let pollSignature = "";
  let modalState = null;
  let detailDom = null;

  const url = ctx && ctx.url ? ctx.url : null;
  const issueParam = url && url.searchParams ? url.searchParams.get("issue") || "" : "";
  const numberParam = url && url.searchParams ? url.searchParams.get("number") || "" : "";
  const runParam = url && url.searchParams ? url.searchParams.get("run") || "" : "";

  const state = {
    tab: runParam ? "runs" : "issues",
    status: null,
    statusLoading: true,
    statusErr: null,
    focus: null,
    issues: {
      scope: "mine",
      state: "open",
      q: "",
      items: [],
      loaded: false,
      loading: false,
      err: null,
    },
    runs: {
      items: [],
      loaded: false,
      loading: false,
      inFlight: false,
      err: null,
      actionErr: null,
    },
    sessions: {
      items: [],
      loaded: false,
      loading: false,
      inFlight: false,
      err: null,
    },
    selectedRunId: runParam || null,
    detail: null,
    repos: {
      data: null,
      loaded: false,
      loading: false,
      inFlight: false,
      err: null,
      actionErr: null,
      adding: false,
      formErr: null,
      removing: null,
      savingWs: false,
      wsErr: null,
      wsMsg: null,
    },
  };

  if (issueParam || numberParam) {
    if (issueParam && numberParam) {
      state.focus = { repo: issueParam, number: numberParam, status: "loading", issue: null, error: null, opened: false };
    } else {
      state.focus = {
        repo: issueParam,
        number: numberParam,
        status: "error",
        issue: null,
        error: new Error("Informe repo e número da issue (?issue=org/repo&number=1)."),
        opened: false,
      };
    }
  }

  function makeEmptyDetail(runId) {
    return {
      runId: runId || null,
      run: null,
      log: "",
      truncated: false,
      loading: !!runId,
      inFlight: false,
      err: null,
      fetchErr: null,
      msg: null,
      sending: false,
    };
  }
  state.detail = makeEmptyDetail(state.selectedRunId || null);

  // --- elementos fixos da página -------------------------------------------
  const wsBtn = h("button", { type: "button", class: "ag-tool ag-ws-btn" });
  const agentsSlot = h("span", { class: "ag-agents-slot" });
  const refreshBtn = h("button", { type: "button", class: "ag-tool ag-refresh-btn" }, "Atualizar");
  const toolboxEl = h("div", { class: "ag-toolbox" }, wsBtn, agentsSlot, refreshBtn);

  const tabButtons = new Map();
  const tabsEl = h("nav", { class: "ag-tabs", role: "tablist", "aria-label": "Seções de agentes" });
  for (const [tab, label] of TAB_ITEMS) {
    const btn = h("button", {
      type: "button",
      class: "ag-tab",
      role: "tab",
      "data-tab": tab,
      onclick: () => { if (alive && state.tab !== tab) activateTab(tab); },
    }, label);
    tabButtons.set(tab, btn);
    tabsEl.append(btn);
  }
  const bodyEl = h("div", { class: "ag-body" });

  fill(el,
    h("header", { class: "page-head ag-head" },
      h("div", { class: "crumb" }, "EasyWork / Agentes"),
      h("div", { class: "row ag-head-row" },
        h("h1", null, "Agentes e Issues"),
        h("span", { class: "spacer" }),
        toolboxEl),
      h("div", { class: "muted" }, "Gerencie issues, inicie agentes locais e acompanhe execuções, terminais e sessões.")),
    tabsEl,
    bodyEl);

  let issuesUi = null;
  let runsUi = null;
  let reposUi = null;
  let sessionsUi = null;

  // --- limpeza do terminal --------------------------------------------------
  function disposeDetailDom(reset = true) {
    const refs = detailDom;
    if (!refs) return;
    detailDom = null;
    const ctrl = refs.term;
    refs.term = null;
    if (!ctrl) return;
    ctrl.disposed = true;
    if (ctrl.resizeTimer) {
      clearTimeout(ctrl.resizeTimer);
      ctrl.resizeTimer = null;
    }
    if (ctrl.retryTimer) {
      clearTimeout(ctrl.retryTimer);
      ctrl.retryTimer = null;
    }
    if (typeof ctrl.retryResolve === "function") {
      const resolve = ctrl.retryResolve;
      ctrl.retryResolve = null;
      try { resolve(false); } catch { /* ignore */ }
    }
    if (ctrl.observer) {
      try { ctrl.observer.disconnect(); } catch { /* ignore */ }
      ctrl.observer = null;
    }
    if (ctrl.onWinResize) {
      try { window.removeEventListener("resize", ctrl.onWinResize); } catch { /* ignore */ }
      ctrl.onWinResize = null;
    }
    if (ctrl.term) {
      if (reset) {
        try { ctrl.term.reset(); } catch { /* ignore */ }
      }
      try { if (ctrl.term.options) ctrl.term.options.disableStdin = true; } catch { /* ignore */ }
      try { ctrl.term.dispose(); } catch { /* ignore */ }
      ctrl.term = null;
    }
    ctrl.fit = null;
    ctrl.cursor = 0;
  }

  // --- modal / overlay ------------------------------------------------------
  function closeModal() {
    if (!modalState) return;
    const m = modalState;
    modalState = null;
    try { document.removeEventListener("keydown", m.keyHandler, true); } catch { /* ignore */ }
    if (m.back && m.back.parentNode) m.back.parentNode.removeChild(m.back);
    if (m.onClose) { try { m.onClose(); } catch { /* ignore */ } }
    const prev = m.previousFocus;
    if (prev && typeof prev.focus === "function" && document.contains(prev)) {
      try { prev.focus(); } catch { /* ignore */ }
    }
  }

  function showOverlay(build) {
    closeModal();
    const back = h("div", { class: "ag-modal-back" });
    const modalEl = h("div", { class: "ag-modal", role: "dialog", "aria-modal": "true" });
    const handle = {
      busy: false,
      onClose: null,
      back,
      modalEl,
      previousFocus: document.activeElement,
      keyHandler: null,
    };
    modalEl.addEventListener("click", (e) => e.stopPropagation());
    back.addEventListener("click", (e) => {
      if (e.target === back && !handle.busy) closeModal();
    });
    handle.keyHandler = (e) => {
      if (modalState !== handle) return;
      if (e.key === "Escape") {
        if (!handle.busy) { e.preventDefault(); closeModal(); }
        return;
      }
      if (e.key === "Tab") trapFocus(e, modalEl);
    };
    back.append(modalEl);
    const content = build(handle);
    if (Array.isArray(content)) {
      for (const node of content) if (node != null && node !== false) modalEl.append(node);
    } else if (content != null) {
      modalEl.append(content);
    }
    document.body.append(back);
    document.addEventListener("keydown", handle.keyHandler, true);
    modalState = handle;
    return handle;
  }

  function openConfirm({ title, message, confirmLabel, onConfirm }) {
    let busy = false;
    let handle = null;
    const errEl = h("div", { class: "ag-modal-err", role: "alert", hidden: true });
    const confirmBtn = h("button", { type: "button", class: "danger ag-confirm-btn" }, confirmLabel || "Confirmar");
    const cancelBtn = h("button", { type: "button" }, "Cancelar");
    const setBusy = (b) => {
      busy = b;
      if (handle) handle.busy = b;
      confirmBtn.disabled = b;
      cancelBtn.disabled = b;
      confirmBtn.textContent = b ? "Aguarde…" : (confirmLabel || "Confirmar");
    };
    cancelBtn.addEventListener("click", () => { if (!busy) closeModal(); });
    confirmBtn.addEventListener("click", async () => {
      if (busy) return;
      errEl.hidden = true;
      setBusy(true);
      try {
        await onConfirm();
        if (!alive) return;
        closeModal();
      } catch (err) {
        if (!alive) return;
        setBusy(false);
        errEl.textContent = errMsg(err);
        errEl.hidden = false;
      }
    });
    handle = showOverlay(() => [
      h("h2", null, title || "Confirmar"),
      h("p", { class: "muted" }, message || ""),
      errEl,
      h("div", { class: "ag-modal-actions" }, cancelBtn, confirmBtn),
    ]);
    try { cancelBtn.focus(); } catch { /* ignore */ }
  }

  // --- cabeçalho ------------------------------------------------------------
  function paintTabs() {
    for (const [tab, btn] of tabButtons) {
      const on = state.tab === tab;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    }
  }

  function paintAgents() {
    const s = state.status;
    if (state.statusLoading && !s) {
      fill(agentsSlot, pill("agentes …"));
      return;
    }
    if (!s) {
      if (state.statusErr) {
        const p = pill("status indisponível", "bad");
        p.title = errMsg(state.statusErr);
        fill(agentsSlot, p);
      } else {
        fill(agentsSlot, pill("Nenhum agente instalado", "warn"));
      }
      return;
    }
    const agents = Array.isArray(s.agents) ? s.agents.filter(Boolean) : [];
    if (!agents.length) {
      fill(agentsSlot, pill("Nenhum agente instalado", "warn"));
      return;
    }
    const chips = agents.map((a) => {
      const id = a.id != null ? String(a.id) : "";
      const name = a.name ? String(a.name) : (id || "agente");
      const isDefault = !!a.default || (id && String(s.default_agent || "") === id);
      const chip = pill(name, isDefault ? "accent" : "");
      chip.classList.add("ag-agent-chip");
      const bits = [];
      if (a.path) bits.push(String(a.path));
      if (isDefault) bits.push("agente padrão");
      if (bits.length) chip.title = bits.join(" — ");
      return chip;
    });
    fill(agentsSlot, ...chips);
  }

  function paintToolbox() {
    const s = state.status;
    const ws = s && s.workspace ? s.workspace : null;
    if (state.statusLoading && !s) {
      fill(wsBtn, h("span", { class: "ag-tool-k" }, "workspace"), h("span", { class: "muted" }, "detectando…"));
      wsBtn.title = "Detectando workspace…";
    } else if (ws && ws.valid !== false && ws.root) {
      fill(wsBtn,
        h("span", { class: "ag-tool-k" }, "workspace"),
        h("code", { class: "ag-ws-path" }, ws.root));
      wsBtn.title = `Workspace atual: ${ws.root} — clique para detectar novamente`;
    } else {
      fill(wsBtn, h("span", { class: "ag-tool-k" }, "workspace"), h("strong", null, "detectar"));
      wsBtn.title = state.statusErr
        ? `Erro ao detectar workspace: ${errMsg(state.statusErr)} — clique para tentar de novo`
        : "Clique para detectar o workspace";
    }
    paintAgents();
  }

  // --- status ---------------------------------------------------------------
  async function loadStatus() {
    if (!alive) return;
    if (!state.status) { state.statusLoading = true; paintToolbox(); }
    try {
      const data = await ctx.api("/status");
      if (!alive) return;
      state.status = data || null;
      state.statusErr = null;
      state.statusLoading = false;
    } catch (err) {
      if (!alive) return;
      state.statusErr = err;
      state.statusLoading = false;
    }
    paintToolbox();
    if (alive && state.tab === "repos" && reposUi) renderWorkspaceCard();
  }

  async function detectWorkspace() {
    await loadStatus();
    if (!alive) return;
    if (state.tab === "repos") await loadRepos();
  }
  wsBtn.addEventListener("click", () => { detectWorkspace(); });

  async function refreshCurrent() {
    if (!alive) return;
    refreshBtn.disabled = true;
    try {
      const tasks = [loadStatus()];
      if (state.tab === "issues") tasks.push(loadIssues());
      else if (state.tab === "runs") {
        tasks.push(loadRuns());
        if (state.selectedRunId) {
          tasks.push(loadRunDetail(state.selectedRunId, { silent: !!(state.detail && state.detail.run) }));
        }
      } else if (state.tab === "repos") tasks.push(loadRepos());
      else if (state.tab === "sessions") tasks.push(loadSessions());
      await Promise.allSettled(tasks);
    } finally {
      if (alive) refreshBtn.disabled = false;
    }
  }
  refreshBtn.addEventListener("click", () => { refreshCurrent(); });

  // --- issues ---------------------------------------------------------------
  function clearIssueDebounce() {
    if (issueDebounceTimer) {
      clearTimeout(issueDebounceTimer);
      issueDebounceTimer = null;
    }
  }

  function openIssueViewer(repo, number) {
    if (!repo || number == null || number === "") return;
    window.dispatchEvent(new CustomEvent("easywork:issue-open", { detail: { repo: String(repo), number } }));
  }

  function issueCard(item) {
    const it = item || {};
    const repo = it.repo || "";
    const num = it.number;
    const open = it.state !== "closed";
    const labels = Array.isArray(it.labels) ? it.labels : [];
    const assignees = Array.isArray(it.assignees) ? it.assignees : [];
    const titleBtn = h("button", {
      type: "button",
      class: "ag-issue-title",
      onclick: (e) => { e.stopPropagation(); openIssueViewer(repo, num); },
    }, it.title || `Issue #${num}`);
    const runBtn = h("button", {
      type: "button",
      class: "primary ag-run-issue-btn",
      onclick: (e) => {
        e.stopPropagation();
        if (alive) openStartModal({ repo, number: num, title: it.title || "", url: it.url || "" });
      },
    }, "Rodar agente");

    const labelEls = labels.map((l) => {
      const lb = l || {};
      const hex = String(lb.color || "").replace(/^#/, "");
      const dot = h("span", { class: "ag-label-dot" });
      if (/^[0-9a-f]{6}$/i.test(hex)) dot.style.setProperty("--c", `#${hex}`);
      return h("span", { class: "ag-label", title: lb.name || "" }, dot, lb.name || "");
    });
    const assigneeEls = assignees.map((a) => {
      const login = typeof a === "string" ? a : (a && a.login) || "";
      return login ? h("span", { class: "ag-assignee" }, `@${login}`) : null;
    }).filter(Boolean);

    return h("article", {
      class: "ag-issue",
      "data-repo": repo,
      "data-number": num == null ? "" : String(num),
      onclick: () => { if (alive) openIssueViewer(repo, num); },
    },
      h("div", { class: "ag-issue-main" },
        h("div", { class: "ag-issue-top" },
          h("span", { class: "ag-issue-ref" }, `${repo}#${num}`),
          pill(open ? "aberta" : "fechada", open ? "ok" : ""),
          h("span", { class: "ag-time", title: it.updated_at || "" }, timeAgo(it.updated_at))),
        titleBtn,
        (labelEls.length || assigneeEls.length)
          ? h("div", { class: "ag-issue-meta" },
            labelEls.length ? h("span", { class: "ag-issue-labels" }, ...labelEls) : null,
            assigneeEls.length ? h("span", { class: "ag-assignees" }, ...assigneeEls) : null)
          : null),
      h("div", { class: "ag-issue-actions" }, runBtn));
  }

  function paintIssues() {
    if (!issuesUi) return;
    const st = state.issues;
    const listEl = issuesUi.listEl;
    if (issuesUi.refreshLocalBtn) {
      issuesUi.refreshLocalBtn.disabled = !!st.loading;
      issuesUi.refreshLocalBtn.textContent = st.loading ? "Atualizando…" : "Atualizar";
    }
    if (!st.loaded && (st.loading || !st.err)) {
      fill(listEl, h("div", { class: "skeleton" }, "Carregando issues…"));
      return;
    }
    if (st.err && !(st.items && st.items.length)) {
      fill(listEl, errorBox(st.err, () => { loadIssues(); }));
      return;
    }
    const items = Array.isArray(st.items) ? st.items : [];
    const children = [];
    if (st.err) children.push(h("div", { class: "ag-inline-warn bad", role: "alert" }, `Não foi possível atualizar: ${errMsg(st.err)}`));
    else if (st.loading && st.loaded) children.push(h("div", { class: "ag-inline-updating muted small" }, "Atualizando…"));
    if (!items.length) {
      children.push(h("div", { class: "ag-empty" }, "Nenhuma issue encontrada com esses filtros."));
    } else {
      for (const it of items) children.push(issueCard(it));
    }
    fill(listEl, ...children);
  }

  function renderFocusBanner() {
    if (!issuesUi) return;
    const f = state.focus;
    if (!f) { fill(issuesUi.focusEl); return; }
    if (f.status === "ok" && f.issue) {
      const issue = f.issue;
      fill(issuesUi.focusEl,
        h("div", { class: "ag-focus" },
          h("div", { class: "ag-focus-info" },
            h("span", { class: "ag-tool-k" }, "Issue recebida do Issue Viewer"),
            h("span", { class: "ag-focus-title" }, issue.title || `Issue #${issue.number}`),
            h("span", { class: "ag-focus-ref" }, `${issue.repo}#${issue.number}`)),
          h("div", { class: "ag-issue-actions" },
            issue.url ? h("a", { href: issue.url, target: "_blank", rel: "noopener", class: "ag-link" }, "GitHub") : null,
            h("button", {
              type: "button",
              class: "primary",
              onclick: () => { if (alive) openStartModal(issue); },
            }, "Iniciar agente"))));
      return;
    }
    if (f.status === "error") {
      fill(issuesUi.focusEl,
        h("div", { class: "notice warn ag-focus-error" },
          h("h3", null, "Issue não encontrada"),
          h("p", { class: "muted" }, f.error ? errMsg(f.error) : "Não foi possível carregar a issue."),
          h("button", { type: "button", onclick: () => { loadFocusIssue(); } }, "Tentar de novo")));
      return;
    }
    fill(issuesUi.focusEl, h("div", { class: "ag-focus muted small" }, "Carregando issue…"));
  }

  function buildIssuesShell() {
    const focusEl = h("div", { class: "ag-focus-slot" });
    const scopeSelect = makeSelect(ISSUE_SCOPES, state.issues.scope, { class: "ag-filter-scope", "aria-label": "Escopo das issues" });
    const stateSelect = makeSelect(ISSUE_STATES, state.issues.state, { class: "ag-filter-state", "aria-label": "Estado das issues" });
    const searchInput = h("input", {
      type: "text",
      class: "ag-search",
      value: state.issues.q,
      placeholder: "Buscar issues (Enter para buscar)",
      "aria-label": "Buscar issues",
    });
    const localRefresh = h("button", { type: "button", onclick: () => { loadIssues(); } }, "Atualizar");
    const listEl = h("div", { class: "ag-issue-list" });

    scopeSelect.addEventListener("change", () => {
      state.issues.scope = scopeSelect.value;
      loadIssues();
    });
    stateSelect.addEventListener("change", () => {
      state.issues.state = stateSelect.value;
      loadIssues();
    });
    searchInput.addEventListener("input", () => {
      state.issues.q = searchInput.value;
      clearIssueDebounce();
      issueDebounceTimer = setTimeout(() => {
        issueDebounceTimer = null;
        if (alive && state.tab === "issues") loadIssues();
      }, ISSUE_SEARCH_DEBOUNCE_MS);
    });
    searchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        clearIssueDebounce();
        state.issues.q = searchInput.value;
        loadIssues();
      }
    });

    issuesUi = { focusEl, listEl, scopeSelect, stateSelect, searchInput, refreshLocalBtn: localRefresh };
    fill(bodyEl, h("div", { class: "ag-tab-pane ag-issues-tab" },
      focusEl,
      h("div", { class: "ag-filters" }, scopeSelect, stateSelect, searchInput, localRefresh),
      listEl));
    renderFocusBanner();
    paintIssues();
  }

  async function loadIssues() {
    if (!alive) return;
    const st = state.issues;
    st.loading = true;
    if (st.loaded) st.err = null;
    if (issuesUi) paintIssues();
    const params = new URLSearchParams();
    params.set("scope", st.scope);
    params.set("state", st.state);
    params.set("q", st.q || "");
    params.set("limit", "30");
    try {
      const data = await ctx.api(`/issues?${params.toString()}`);
      if (!alive) return;
      st.items = data && Array.isArray(data.items) ? data.items : [];
      st.loaded = true;
      st.err = null;
      st.loading = false;
    } catch (err) {
      if (!alive) return;
      st.loading = false;
      st.err = err;
    }
    if (issuesUi) paintIssues();
  }

  async function loadFocusIssue() {
    const f = state.focus;
    if (!f || !alive) return;
    if (!f.repo || !f.number) {
      f.status = "error";
      if (alive) renderFocusBanner();
      return;
    }
    f.status = "loading";
    f.error = null;
    renderFocusBanner();
    try {
      const data = await ctx.api(`/issue?repo=${encodeURIComponent(f.repo)}&number=${encodeURIComponent(f.number)}`);
      if (!alive) return;
      const issue = data && data.issue ? data.issue : null;
      if (!issue) throw new Error("Issue não encontrada.");
      f.issue = {
        repo: issue.repo || f.repo,
        number: issue.number != null ? issue.number : f.number,
        title: issue.title || "",
        url: issue.url || "",
        state: issue.state || "",
        labels: issue.labels || [],
        assignees: issue.assignees || [],
        body: issue.body || "",
      };
      f.status = "ok";
      renderFocusBanner();
      if (!f.opened) {
        f.opened = true;
        openStartModal(f.issue);
      }
    } catch (err) {
      if (!alive) return;
      f.status = "error";
      f.error = err;
      renderFocusBanner();
    }
  }

  // --- modal de início ------------------------------------------------------
  function openStartModal(issue) {
    if (!issue || !issue.repo || issue.number == null || issue.number === "") return;
    const normalized = {
      repo: String(issue.repo),
      number: issue.number,
      title: issue.title || "",
      url: issue.url || "",
    };
    let handle = null;
    const errorEl = h("div", { class: "ag-modal-err", role: "alert", hidden: true });

    const agents = state.status && Array.isArray(state.status.agents) ? state.status.agents : [];
    const defaultAgent = String(
      (state.status && state.status.default_agent)
      || (state.status && state.status.config && state.status.config.default_agent)
      || "",
    );
    const options = agents.map((a) => ({
      value: String(a && a.id != null ? a.id : ""),
      label: a && a.name ? (a.default ? `${a.name} (padrão)` : a.name) : String(a && a.id != null ? a.id : ""),
    })).filter((o) => o.value !== "");
    let agentSelect;
    if (options.length) {
      const hasDefault = options.some((o) => o.value === defaultAgent);
      agentSelect = makeSelect(options, hasDefault ? defaultAgent : options[0].value, { class: "ag-agent-select" });
    } else {
      agentSelect = makeSelect([{ value: "", label: "Nenhum agente disponível" }], "", { class: "ag-agent-select" });
    }
    const objectiveEl = h("textarea", {
      class: "ag-objective",
      rows: "2",
      placeholder: "Ex.: pode seguir para a Fase 2; foque primeiro nos testes",
    });
    const labelEl = h("span", null, "Iniciar");
    const spinner = h("span", { class: "ag-spin", hidden: true, "aria-hidden": "true" });
    const startBtn = h("button", { type: "button", class: "primary ag-start-btn" }, labelEl, spinner);
    const cancelBtn = h("button", { type: "button" }, "Cancelar");

    const setBusy = (busy) => {
      if (handle) handle.busy = busy;
      startBtn.disabled = busy;
      cancelBtn.disabled = busy;
      spinner.hidden = !busy;
      labelEl.textContent = busy ? "Iniciando…" : "Iniciar";
      agentSelect.disabled = busy;
      objectiveEl.disabled = busy;
    };

    cancelBtn.addEventListener("click", () => { if (!handle || !handle.busy) closeModal(); });
    startBtn.addEventListener("click", async () => {
      if (handle && handle.busy) return;
      const agent = agentSelect.value || "";
      const objective = objectiveEl.value.trim();
      errorEl.hidden = true;
      errorEl.textContent = "";
      setBusy(true);
      try {
        const issuePayload = { repo: normalized.repo, number: normalized.number };
        if (normalized.title) issuePayload.title = normalized.title;
        if (normalized.url) issuePayload.url = normalized.url;
        const data = await ctx.api("/runs", {
          method: "POST",
          body: { issue: issuePayload, agent, objective },
        });
        if (!alive) return;
        const run = data && data.run ? data.run : null;
        if (!run || !run.id) throw new Error("Resposta inválida ao iniciar a execução.");
        setBusy(false);
        closeModal();
        await afterRunStarted(run);
      } catch (err) {
        if (!alive) return;
        setBusy(false);
        errorEl.textContent = errMsg(err);
        errorEl.hidden = false;
      }
    });

    handle = showOverlay(() => [
      h("h2", null, "Iniciar agente"),
      h("div", { class: "ag-modal-issue" },
        h("span", { class: "ag-modal-issue-ref" }, `${normalized.repo}#${normalized.number}`),
        h("span", { class: "ag-modal-issue-title" }, normalized.title || "Sem título"),
        normalized.url ? h("a", { href: normalized.url, target: "_blank", rel: "noopener", class: "small" }, "Abrir no GitHub") : null),
      h("label", { class: "ag-modal-field" }, "Agente", agentSelect),
      h("label", { class: "ag-modal-field" }, "Objetivo (opcional)", objectiveEl),
      h("div", { class: "ag-note" },
        h("strong", null, "Workflow ABC: "),
        "cria a issue home ",
        h("code", null, `issues/${normalized.number}/`),
        ", abre o terminal do agente na pasta da issue e inicia a Fase 1 aguardando sua confirmação para continuar."),
      errorEl,
      h("div", { class: "ag-modal-actions" }, cancelBtn, startBtn),
    ]);
    try { objectiveEl.focus(); } catch { /* ignore */ }
  }

  async function afterRunStarted(run) {
    const id = run.id;
    disposeDetailDom(true);
    state.selectedRunId = id;
    state.detail = makeEmptyDetail(id);
    state.runs.items = [run, ...(state.runs.items || []).filter((r) => r && String(r.id) !== String(id))];
    await activateTab("runs", { load: false });
    if (!alive) return;
    renderRunsList();
    const tasks = [loadRunDetail(id)];
    if (!state.runs.loaded && !state.runs.inFlight) {
      tasks.push((async () => {
        await loadRuns();
        if (!alive) return;
        const has = (state.runs.items || []).some((r) => r && String(r.id) === String(id));
        if (!has) {
          state.runs.items = [run, ...(state.runs.items || [])];
          renderRunsList();
        }
      })());
    }
    await Promise.allSettled(tasks);
  }

  // --- execuções ------------------------------------------------------------
  function mergeRunIntoList(run, upsert = false) {
    if (!run || run.id == null) return;
    const items = Array.isArray(state.runs.items) ? state.runs.items : [];
    const idx = items.findIndex((r) => r && String(r.id) === String(run.id));
    if (idx >= 0) {
      const next = items.slice();
      next[idx] = { ...next[idx], ...run };
      state.runs.items = next;
    } else if (upsert) {
      state.runs.items = [{ ...run }, ...items];
    }
  }

  function sortedRuns() {
    return sortedRunsFrom(state.runs.items);
  }

  function renderRunsList() {
    if (!runsUi) return;
    const st = state.runs;
    const listEl = runsUi.listEl;
    if (!st.loaded && (st.loading || !st.err)) {
      fill(listEl, h("div", { class: "skeleton" }, "Carregando execuções…"));
      return;
    }
    if (st.err && !(st.items && st.items.length)) {
      fill(listEl, errorBox(st.err, () => { loadRuns(); }));
      return;
    }
    const children = [];
    if (st.actionErr) children.push(h("div", { class: "ag-inline-warn bad", role: "alert" }, errMsg(st.actionErr)));
    if (st.err) children.push(h("div", { class: "ag-inline-warn bad", role: "alert" }, `Não foi possível atualizar: ${errMsg(st.err)}`));
    const runs = sortedRuns();
    if (!runs.length) {
      children.push(h("div", { class: "ag-empty" }, "Nenhuma execução ainda. Inicie um agente a partir de uma issue."));
    } else {
      for (const r of runs) {
        const si = runStatusInfo(r.status);
        const issue = r.issue || {};
        const selected = state.selectedRunId != null && String(state.selectedRunId) === String(r.id);
        const row = h("button", {
          type: "button",
          class: `ag-run-row${selected ? " on" : ""}`,
          "data-run-id": r.id == null ? "" : String(r.id),
          onclick: () => { if (alive) selectRun(r.id); },
        },
          h("div", { class: "ag-run-row-top" },
            pill(si.label, si.tone),
            h("span", { class: "ag-issue-ref mono" }, `${issue.repo || ""}#${issue.number != null ? issue.number : ""}`),
            h("span", { class: "spacer" }),
            h("span", { class: "ag-time", title: r.updated_at || r.created_at || "" }, timeAgo(r.updated_at || r.created_at))),
          h("div", { class: "ag-run-row-sub" },
            h("span", null, r.agent_name || r.agent || "agente"),
            r.state ? h("span", null, `· ${runStateInfo(r.state).label}`) : null),
          issue.title ? h("div", { class: "ag-run-row-title", title: issue.title }, issue.title) : null);
        children.push(row);
      }
    }
    fill(listEl, ...children);
  }

  function paintRunningState(refs, running) {
    refs.running = !!running;
    if (refs.termStatusEl) {
      fill(refs.termStatusEl, pill(refs.running ? "rodando" : "encerrado", refs.running ? "accent" : ""));
    }
    if (refs.closedEl) refs.closedEl.hidden = refs.running;
    const disabled = !refs.running || !!refs.sending;
    if (refs.inputEl) refs.inputEl.disabled = disabled;
    if (refs.sendBtn) {
      refs.sendBtn.disabled = disabled;
      refs.sendBtn.textContent = refs.sending ? "Enviando…" : "Enviar";
    }
    const ctrl = refs.term;
    if (ctrl && ctrl.term) {
      try { if (ctrl.term.options) ctrl.term.options.disableStdin = !refs.running; } catch { /* ignore */ }
    }
  }

  function scheduleTerminalResize(refs, ctrl) {
    if (!refs || !ctrl || ctrl.disposed || ctrl !== refs.term) return;
    if (!refs.running) return;
    if (ctrl.resizeTimer) clearTimeout(ctrl.resizeTimer);
    ctrl.resizeTimer = setTimeout(() => {
      ctrl.resizeTimer = null;
      if (!alive || ctrl.disposed || ctrl !== refs.term || detailDom !== refs) return;
      if (!refs.running) return;
      const term = ctrl.term;
      if (!term) return;
      const cols = Number(term.cols) || 80;
      const rows = Number(term.rows) || 24;
      Promise.resolve(ctx.api("/runs/resize", {
        method: "POST",
        body: { id: refs.runId, cols, rows },
      })).catch(() => { /* redimensionamento é melhor-esforço */ });
    }, RESIZE_DEBOUNCE_MS);
  }

  function sleepCtrl(ctrl, ms) {
    return new Promise((resolve) => {
      ctrl.retryResolve = resolve;
      ctrl.retryTimer = setTimeout(() => {
        ctrl.retryTimer = null;
        ctrl.retryResolve = null;
        resolve(true);
      }, ms);
    });
  }

  async function runOutputLoop(refs, ctrl) {
    let cursor = 0;
    ctrl.cursor = 0;
    while (!ctrl.disposed && ctrl === refs.term && alive && detailDom === refs) {
      if (state.selectedRunId == null || String(state.selectedRunId) !== String(refs.runId)) return;
      const query = refs.running
        ? `id=${encodeURIComponent(String(refs.runId))}&after=${encodeURIComponent(String(cursor))}&wait=1`
        : `id=${encodeURIComponent(String(refs.runId))}&after=${encodeURIComponent(String(cursor))}&wait=0`;
      let res;
      try {
        res = await ctx.api(`/runs/output?${query}`);
      } catch (err) {
        if (!alive || ctrl.disposed || ctrl !== refs.term || detailDom !== refs) return;
        if (state.detail && String(state.detail.runId) === String(refs.runId)) {
          state.detail.fetchErr = err;
          renderRunDetail();
        }
        if (!refs.running) return;
        const shouldContinue = await sleepCtrl(ctrl, 1000);
        if (!shouldContinue) return;
        continue;
      }
      if (!alive || ctrl.disposed || ctrl !== refs.term || detailDom !== refs) return;
      if (!res || typeof res !== "object") {
        if (!refs.running) return;
        const shouldContinue = await sleepCtrl(ctrl, 500);
        if (!shouldContinue) return;
        continue;
      }
      if (res.truncated) {
        try { if (ctrl.term) ctrl.term.reset(); } catch { /* ignore */ }
      }
      const chunk = typeof res.data === "string" ? res.data : "";
      if (chunk) {
        try { if (ctrl.term) ctrl.term.write(chunk); } catch { /* ignore */ }
      }
      if (res.next != null && Number.isFinite(Number(res.next))) {
        cursor = Number(res.next);
        ctrl.cursor = cursor;
      }
      const hasData = chunk.length > 0;
      const resRunning = typeof res.running === "boolean"
        ? res.running
        : (res.status != null ? String(res.status) === "running" : refs.running);
      if (!resRunning) {
        if (refs.running) {
          paintRunningState(refs, false);
          const d = state.detail;
          if (d && String(d.runId) === String(refs.runId) && d.run && d.run.status === "running") {
            const nextStatus = res.status != null && String(res.status) !== "running" ? String(res.status) : "stopped";
            d.run = {
              ...d.run,
              status: nextStatus,
              exit_code: res.exit_code != null ? res.exit_code : d.run.exit_code,
            };
            mergeRunIntoList(d.run);
            renderRunsList();
            renderRunDetail();
            updatePolls();
          }
        }
        if (!hasData) break;
      } else if (!refs.running) {
        paintRunningState(refs, true);
      }
    }
  }

  async function startTerminal(refs) {
    if (!refs || refs.termStarted) return;
    refs.termStarted = true;
    try {
      await ensureVendor();
    } catch (err) {
      if (!alive || detailDom !== refs) return;
      if (refs.termHintEl) refs.termHintEl.hidden = true;
      if (refs.termErrorEl) {
        refs.termErrorEl.textContent = `Não foi possível carregar o terminal: ${errMsg(err)}`;
        refs.termErrorEl.hidden = false;
      }
      return;
    }
    if (!alive || detailDom !== refs) return;
    if (state.selectedRunId == null || String(state.selectedRunId) !== String(refs.runId)) return;

    const ctrl = {
      disposed: false,
      term: null,
      fit: null,
      observer: null,
      resizeTimer: null,
      retryTimer: null,
      retryResolve: null,
      onWinResize: null,
      cursor: 0,
    };
    refs.term = ctrl;
    try {
      const term = new window.Terminal({ ...TERM_OPTIONS, theme: { ...TERM_OPTIONS.theme } });
      ctrl.term = term;
      if (window.FitAddon && window.FitAddon.FitAddon) {
        ctrl.fit = new window.FitAddon.FitAddon();
        if (typeof term.loadAddon === "function") term.loadAddon(ctrl.fit);
      }
      term.open(refs.terminalHost);
      if (refs.termHintEl) refs.termHintEl.hidden = true;
      if (refs.termErrorEl) refs.termErrorEl.hidden = true;
      try {
        if (ctrl.fit && typeof ctrl.fit.fit === "function") ctrl.fit.fit();
      } catch { /* fit inicial é melhor-esforço */ }

      if (typeof term.onData === "function") {
        term.onData((data) => {
          if (!alive || ctrl.disposed || detailDom !== refs || !refs.running) return;
          if (state.selectedRunId == null || String(state.selectedRunId) !== String(refs.runId)) return;
          if (data == null || data === "") return;
          Promise.resolve(ctx.api("/runs/input", {
            method: "POST",
            body: { id: refs.runId, data: String(data) },
          })).catch((err) => {
            if (!alive || ctrl.disposed || detailDom !== refs) return;
            if (state.detail && String(state.detail.runId) === String(refs.runId)) {
              state.detail.msg = { text: errMsg(err), tone: "bad" };
              renderRunDetail();
            }
          });
        });
      }

      const RO = (typeof window.ResizeObserver === "function" && window.ResizeObserver)
        || (typeof ResizeObserver === "function" ? ResizeObserver : null);
      const onResize = () => {
        if (!alive || ctrl.disposed || ctrl !== refs.term || detailDom !== refs) return;
        try {
          if (ctrl.fit && typeof ctrl.fit.fit === "function") ctrl.fit.fit();
        } catch { /* ignore */ }
        scheduleTerminalResize(refs, ctrl);
      };
      if (RO) {
        ctrl.observer = new RO(onResize);
        ctrl.observer.observe(refs.terminalHost);
      }
      ctrl.onWinResize = onResize;
      window.addEventListener("resize", onResize);

      paintRunningState(refs, refs.running);
      runOutputLoop(refs, ctrl);
    } catch (err) {
      ctrl.disposed = true;
      if (ctrl.observer) {
        try { ctrl.observer.disconnect(); } catch { /* ignore */ }
        ctrl.observer = null;
      }
      if (ctrl.onWinResize) {
        try { window.removeEventListener("resize", ctrl.onWinResize); } catch { /* ignore */ }
        ctrl.onWinResize = null;
      }
      if (ctrl.resizeTimer) {
        clearTimeout(ctrl.resizeTimer);
        ctrl.resizeTimer = null;
      }
      if (ctrl.term) {
        try { ctrl.term.dispose(); } catch { /* ignore */ }
        ctrl.term = null;
      }
      if (refs.term === ctrl) refs.term = null;
      if (!alive || detailDom !== refs) return;
      if (refs.termHintEl) refs.termHintEl.hidden = true;
      if (refs.termErrorEl) {
        refs.termErrorEl.textContent = `Não foi possível abrir o terminal: ${errMsg(err)}`;
        refs.termErrorEl.hidden = false;
      }
    }
  }

  function buildRunDetailDom(initialRun) {
    const runId = initialRun.id;
    const statusSlot = h("span", { class: "ag-run-status" });
    const stateSlot = h("span", { class: "ag-run-state" });
    const issueBtn = h("button", { type: "button", class: "ag-run-issue mono" });
    const titleEl = h("span", { class: "ag-run-title" });
    const meta = {
      agent: h("span"),
      workspace: h("code", { class: "ag-path" }),
      issueHome: h("code", { class: "ag-path" }),
      created: h("span"),
      updated: h("span"),
    };
    const msgEl = h("div", { class: "ag-run-msg", role: "status", hidden: true });
    const truncatedEl = h("span", { class: "ag-warn-text", hidden: true }, "início omitido");
    const logEl = h("pre", { class: "ag-log", tabindex: "0" });
    const inputEl = h("input", {
      type: "text",
      class: "ag-msg-input",
      placeholder: "Enviar ao terminal (Enter envia)",
      "aria-label": "Enviar ao terminal",
    });
    const sendBtn = h("button", { type: "button", class: "primary ag-send-btn" }, "Enviar");
    const composerEl = h("div", { class: "ag-composer" }, inputEl, sendBtn);
    const stopBtn = h("button", { type: "button", class: "danger ag-stop-btn" }, "Parar");
    const refreshDetailBtn = h("button", { type: "button" }, "Atualizar");
    const copyBtn = h("button", { type: "button" }, "Copiar log");
    const termStatusEl = h("span", { class: "ag-term-status" });
    const closedEl = h("div", { class: "ag-inline-warn warn ag-term-closed", role: "status", hidden: true }, "Sessão encerrada");
    const termHintEl = h("div", { class: "ag-term-hint muted small" }, "Carregando terminal…");
    const termErrorEl = h("div", { class: "ag-inline-warn bad ag-term-error", role: "alert", hidden: true });
    const terminalHost = h("div", {
      class: "ag-terminal",
      "aria-label": "Terminal da execução",
    });
    const logDetails = h("details", { class: "ag-log-details" },
      h("summary", null, "Log em texto"),
      h("div", { class: "ag-log-meta" }, truncatedEl),
      logEl);

    const refs = {
      runId,
      statusSlot,
      stateSlot,
      issueBtn,
      titleEl,
      meta,
      msgEl,
      truncatedEl,
      logEl,
      inputEl,
      sendBtn,
      composerEl,
      stopBtn,
      refreshBtn: refreshDetailBtn,
      copyBtn,
      termStatusEl,
      closedEl,
      termHintEl,
      termErrorEl,
      terminalHost,
      lastLog: null,
      root: null,
      term: null,
      termStarted: false,
      running: false,
      sending: false,
    };

    issueBtn.addEventListener("click", () => {
      const r = state.detail && state.detail.run;
      if (!r) return;
      openIssueViewer(r.issue && r.issue.repo, r.issue ? r.issue.number : null);
    });
    stopBtn.addEventListener("click", () => {
      const r = state.detail && state.detail.run;
      if (r) askStopRun(r);
    });
    refreshDetailBtn.addEventListener("click", () => {
      if (state.detail && String(state.detail.runId) === String(runId)) loadRunDetail(runId);
    });
    copyBtn.addEventListener("click", () => { copyRunLog(); });
    sendBtn.addEventListener("click", () => {
      if (state.detail && String(state.detail.runId) === String(runId)) sendRunMessage(runId, inputEl.value);
    });
    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        if (!sendBtn.disabled && state.detail && String(state.detail.runId) === String(runId)) {
          sendRunMessage(runId, inputEl.value);
        }
      }
    });

    const metaItem = (k, node) => h("div", { class: "ag-meta-item" },
      h("span", { class: "ag-meta-k" }, k), node);

    const root = h("div", { class: "ag-run-detail-inner" },
      h("div", { class: "ag-run-head" },
        h("div", { class: "ag-run-head-top" },
          statusSlot,
          stateSlot,
          h("span", { class: "spacer" }),
          h("div", { class: "ag-run-actions" }, stopBtn, refreshDetailBtn, copyBtn)),
        h("div", { class: "ag-run-issue-line" }, issueBtn, titleEl),
        h("div", { class: "ag-run-meta" },
          metaItem("Agente", meta.agent),
          metaItem("Workspace", meta.workspace),
          metaItem("Issue home", meta.issueHome),
          metaItem("Criado", meta.created),
          metaItem("Atualizado", meta.updated)),
        msgEl),
      h("section", { class: "ag-term-card" },
        h("div", { class: "ag-term-head" },
          h("strong", null, "Terminal"),
          termStatusEl,
          h("span", { class: "spacer" }),
          h("span", { class: "muted small" }, "interativo")),
        closedEl,
        termHintEl,
        termErrorEl,
        terminalHost,
        composerEl),
      logDetails);
    refs.root = root;
    return refs;
  }

  function updateRunDetailDom(refs, d) {
    const r = d && d.run;
    if (!r) return;
    const si = runStatusInfo(r.status);
    fill(refs.statusSlot, pill(si.label, si.tone));
    if (r.state) {
      const st = runStateInfo(r.state);
      fill(refs.stateSlot, pill(st.label, st.tone));
      refs.stateSlot.title = `estado: ${r.state}`;
    } else {
      fill(refs.stateSlot);
      refs.stateSlot.title = "";
    }
    const repo = r.issue && r.issue.repo ? String(r.issue.repo) : "";
    const num = r.issue && r.issue.number != null ? r.issue.number : "";
    refs.issueBtn.textContent = repo || num !== "" ? `${repo}#${num}` : "issue";
    refs.issueBtn.disabled = !(repo && num !== "");
    refs.issueBtn.title = "Abrir no Issue Viewer";
    refs.titleEl.textContent = (r.issue && r.issue.title) || "";
    refs.meta.agent.textContent = r.agent_name || r.agent || "—";
    refs.meta.workspace.textContent = r.workspace_root || "—";
    refs.meta.issueHome.textContent = r.issue_home || "—";
    refs.meta.created.textContent = formatDateTime(r.created_at);
    refs.meta.updated.textContent = formatDateTime(r.updated_at);

    const running = r.status === "running";
    refs.stopBtn.disabled = !running;
    refs.refreshBtn.disabled = !!d.inFlight;
    refs.copyBtn.disabled = false;

    refs.truncatedEl.hidden = !d.truncated;
    const newLog = typeof d.log === "string" ? d.log : "";
    if (refs.lastLog !== newLog) {
      const first = refs.lastLog == null;
      const near = first || isNearBottom(refs.logEl);
      refs.logEl.textContent = newLog;
      refs.lastLog = newLog;
      if (near) refs.logEl.scrollTop = refs.logEl.scrollHeight;
    }

    const prevSending = refs.sending;
    refs.sending = !!d.sending;
    if (prevSending !== refs.sending) {
      refs.inputEl.disabled = refs.sending || !running;
      refs.sendBtn.disabled = refs.sending || !running;
      refs.sendBtn.textContent = refs.sending ? "Enviando…" : "Enviar";
    }
    paintRunningState(refs, running);

    let msg = d.msg;
    if (!msg && d.fetchErr) msg = { text: `Não foi possível atualizar: ${errMsg(d.fetchErr)}`, tone: "bad" };
    if (msg) {
      refs.msgEl.textContent = msg.text;
      refs.msgEl.className = `ag-run-msg ${msg.tone || ""}`;
      refs.msgEl.hidden = false;
    } else {
      refs.msgEl.hidden = true;
      refs.msgEl.textContent = "";
      refs.msgEl.className = "ag-run-msg";
    }
  }

  function renderRunDetail() {
    if (!runsUi) return;
    const container = runsUi.detailEl;
    const d = state.detail;
    if (!state.selectedRunId) {
      disposeDetailDom(true);
      fill(container, h("div", { class: "ag-empty" }, "Selecione uma execução para ver detalhes, logs e conversar com o agente."));
      return;
    }
    if (!d || !d.run) {
      if (detailDom) disposeDetailDom(true);
      if (d && d.err) {
        fill(container, errorBox(d.err, () => { loadRunDetail(state.selectedRunId); }));
      } else {
        fill(container, h("div", { class: "skeleton" }, "Carregando execução…"));
      }
      return;
    }
    if (!detailDom || String(detailDom.runId) !== String(d.run.id)) {
      disposeDetailDom(true);
      detailDom = buildRunDetailDom(d.run);
      fill(container, detailDom.root);
      startTerminal(detailDom);
    }
    updateRunDetailDom(detailDom, d);
  }

  function buildRunsShell() {
    const listEl = h("div", { class: "ag-runs-list" });
    const detailEl = h("div", { class: "ag-run-detail" });
    runsUi = { listEl, detailEl };
    fill(bodyEl, h("div", { class: "ag-tab-pane ag-runs" },
      h("section", { class: "ag-runs-list-card" },
        h("div", { class: "ag-section-head" },
          h("h2", null, "Execuções"),
          h("span", { class: "spacer" }),
          h("span", { class: "muted small" }, "Ativas primeiro")),
        listEl),
      detailEl));
    renderRunsList();
    renderRunDetail();
  }

  function selectRun(id) {
    if (id == null || id === "") return;
    const same = state.selectedRunId != null
      && String(state.selectedRunId) === String(id)
      && state.detail
      && String(state.detail.runId) === String(id);
    if (!same) {
      disposeDetailDom(true);
      state.selectedRunId = id;
      state.detail = makeEmptyDetail(id);
    }
    renderRunsList();
    renderRunDetail();
    updatePolls();
    loadRunDetail(id);
  }

  async function loadRuns({ silent = false } = {}) {
    if (!alive) return;
    const st = state.runs;
    if (st.inFlight) return;
    st.inFlight = true;
    if (!silent || !st.loaded) {
      if (!silent) {
        st.loading = true;
        st.err = null;
      }
      if (runsUi) renderRunsList();
    }
    try {
      const data = await ctx.api("/runs?limit=30");
      if (!alive) return;
      st.items = data && Array.isArray(data.runs) ? data.runs : [];
      st.loaded = true;
      st.err = null;
      st.actionErr = null;
    } catch (err) {
      if (!alive) return;
      if (!st.loaded) {
        st.err = err;
      } else {
        st.actionErr = err;
      }
    } finally {
      st.inFlight = false;
      if (alive) {
        st.loading = false;
        renderRunsList();
        updatePolls();
      }
    }
  }

  async function loadRunDetail(id, { silent = false } = {}) {
    if (!alive || id == null || id === "") return;
    if (state.detail == null || String(state.detail.runId) !== String(id)) {
      state.detail = makeEmptyDetail(id);
    }
    const d = state.detail;
    if (d.inFlight) return;
    d.inFlight = true;
    if (!d.run) {
      d.loading = true;
      d.err = null;
      d.fetchErr = null;
      if (!silent) renderRunDetail();
    }
    try {
      const data = await ctx.api(`/runs/detail?id=${encodeURIComponent(String(id))}`);
      if (!alive || state.detail !== d || String(state.selectedRunId) !== String(id)) return;
      const run = data && data.run ? data.run : null;
      if (!run) throw new Error("Execução não encontrada.");
      d.run = run;
      d.log = typeof data.log === "string" ? data.log : "";
      d.truncated = !!data.truncated;
      d.loading = false;
      d.err = null;
      d.fetchErr = null;
      mergeRunIntoList(run);
      renderRunsList();
      renderRunDetail();
    } catch (err) {
      if (!alive || state.detail !== d || String(state.selectedRunId) !== String(id)) return;
      d.loading = false;
      if (!d.run) d.err = err;
      else d.fetchErr = err;
      renderRunDetail();
    } finally {
      d.inFlight = false;
      if (alive) {
        renderRunsList();
        updatePolls();
      }
    }
  }

  function askStopRun(run) {
    if (!run) return;
    const issueRef = issueRefOf(run);
    openConfirm({
      title: "Parar execução?",
      message: `Parar a execução de ${issueRef}? O agente em execução será interrompido.`,
      confirmLabel: "Parar",
      onConfirm: async () => {
        const data = await ctx.api("/runs/stop", { method: "POST", body: { id: run.id } });
        if (!alive) return;
        const updated = data && data.run ? data.run : { ...run, status: "stopped" };
        if (state.detail && String(state.detail.runId) === String(run.id)) {
          state.detail.run = updated;
          state.detail.msg = { text: "Execução parada.", tone: "ok" };
          mergeRunIntoList(updated);
          renderRunsList();
          renderRunDetail();
          updatePolls();
          await loadRunDetail(run.id, { silent: true });
        } else {
          mergeRunIntoList(updated);
          renderRunsList();
          updatePolls();
        }
      },
    });
  }

  async function copyRunLog() {
    const d = state.detail;
    if (!d) return;
    let ok = false;
    try { ok = await copyText(d.log || ""); } catch { ok = false; }
    if (!alive || state.detail !== d) return;
    d.msg = { text: ok ? "Log copiado." : "Não foi possível copiar o log.", tone: ok ? "ok" : "bad" };
    renderRunDetail();
  }

  async function sendRunMessage(runId, text) {
    const d = state.detail;
    if (!d || String(d.runId) !== String(runId) || !d.run || d.run.status !== "running" || d.sending) return;
    const trimmed = String(text == null ? "" : text).trim();
    if (!trimmed) return;
    d.sending = true;
    d.msg = null;
    renderRunDetail();
    try {
      const data = await ctx.api("/runs/input", {
        method: "POST",
        body: { id: runId, data: `${trimmed}\r` },
      });
      if (!alive || state.detail !== d) return;
      d.sending = false;
      if (data && data.run) {
        d.run = data.run;
        mergeRunIntoList(data.run);
      }
      d.msg = { text: "Mensagem enviada.", tone: "ok" };
      if (detailDom && detailDom.inputEl) detailDom.inputEl.value = "";
      renderRunsList();
      renderRunDetail();
      updatePolls();
    } catch (err) {
      if (!alive || state.detail !== d) return;
      d.sending = false;
      d.msg = { text: errMsg(err), tone: "bad" };
      renderRunDetail();
    }
  }

  // --- sessões --------------------------------------------------------------
  function sessionCard(run) {
    const r = run || {};
    const si = runStatusInfo(r.status);
    const issue = r.issue || {};
    const ref = `${issue.repo || ""}#${issue.number != null ? issue.number : ""}`;
    const updatedAt = r.updated_at || r.created_at || "";
    const open = (e) => {
      if (e && e.stopPropagation) e.stopPropagation();
      if (alive) openRun(r.id);
    };
    const row = h("article", {
      class: "ag-session-row",
      "data-run-id": r.id == null ? "" : String(r.id),
      onclick: open,
    },
      h("div", { class: "ag-session-top" },
        pill(si.label, si.tone),
        h("span", { class: "ag-issue-ref mono" }, ref),
        h("span", { class: "spacer" }),
        h("span", { class: "ag-time", title: updatedAt }, timeAgo(updatedAt))),
      h("div", { class: "ag-session-sub" },
        h("span", { class: "ag-session-agent" }, r.agent_name || r.agent || "agente")),
      issue.title ? h("div", { class: "ag-session-title", title: issue.title }, issue.title) : null,
      h("div", { class: "ag-session-foot" },
        h("span", { class: "ag-session-updated muted small" }, `atualizado ${formatDateTime(updatedAt)}`),
        h("span", { class: "spacer" }),
        h("button", {
          type: "button",
          class: "primary ag-session-open",
          onclick: open,
        }, "Abrir terminal")));
    return row;
  }

  function renderSessions() {
    if (!sessionsUi) return;
    const listEl = sessionsUi.listEl;
    const st = state.sessions;
    if (!st.loaded && (st.loading || !st.err)) {
      fill(listEl, h("div", { class: "skeleton" }, "Carregando sessões…"));
      return;
    }
    if (st.err && !(st.items && st.items.length)) {
      fill(listEl, errorBox(st.err, () => { loadSessions(); }));
      return;
    }
    const children = [];
    if (st.err) children.push(h("div", { class: "ag-inline-warn bad", role: "alert" }, `Não foi possível atualizar: ${errMsg(st.err)}`));
    const runs = sortedRunsFrom(st.items);
    if (!runs.length) {
      children.push(h("div", { class: "ag-empty" }, "Nenhuma sessão ainda."));
    } else {
      for (const r of runs) children.push(sessionCard(r));
    }
    fill(listEl, ...children);
  }

  function buildSessionsShell() {
    const listEl = h("div", { class: "ag-sessions-list" });
    sessionsUi = { listEl };
    fill(bodyEl, h("div", { class: "ag-tab-pane ag-sessions" },
      h("section", { class: "card ag-sessions-card" },
        h("div", { class: "ag-section-head" },
          h("h2", null, "Sessões"),
          h("span", { class: "spacer" }),
          h("span", { class: "muted small" }, "Ativas primeiro")),
        listEl)));
    renderSessions();
  }

  async function loadSessions({ silent = false } = {}) {
    if (!alive) return;
    const st = state.sessions;
    if (st.inFlight) return;
    st.inFlight = true;
    if (!silent || !st.loaded) {
      if (!silent) {
        st.loading = true;
        st.err = null;
      }
      if (sessionsUi) renderSessions();
    }
    try {
      const data = await ctx.api("/runs?limit=30");
      if (!alive) return;
      st.items = data && Array.isArray(data.runs) ? data.runs : [];
      st.loaded = true;
      st.err = null;
    } catch (err) {
      if (!alive) return;
      st.err = err;
    } finally {
      st.inFlight = false;
      if (alive) {
        st.loading = false;
        renderSessions();
        updatePolls();
      }
    }
  }

  async function openRun(id) {
    if (id == null || id === "" || !alive) return;
    if (state.tab === "runs") {
      selectRun(id);
      return;
    }
    disposeDetailDom(true);
    state.selectedRunId = id;
    state.detail = makeEmptyDetail(id);
    await activateTab("runs", { load: true });
  }

  // --- repositórios ---------------------------------------------------------
  function renderWorkspaceCard() {
    if (!reposUi || !reposUi.workspaceSlot) return;
    const r = state.repos;
    const data = r.data;
    const ws = (data && data.workspace) || null;
    const stWs = (state.status && state.status.workspace) || null;
    const root = (ws && ws.root) || (stWs && stWs.root) || "";
    const valid = ws ? ws.valid : (stWs ? stWs.valid : undefined);
    const candidates = Array.isArray(stWs && stWs.candidates)
      ? stWs.candidates
      : (Array.isArray(ws && ws.candidates) ? ws.candidates : []);
    const saving = !!r.savingWs;

    const options = [{ value: "", label: "Candidatos detectados" }];
    for (const c of candidates) {
      if (!c) continue;
      const val = c.root || c.name || "";
      if (!val) continue;
      const label = c.name && c.name !== val ? `${c.name} — ${val}` : val;
      options.push({ value: val, label });
    }
    const input = h("input", {
      type: "text",
      class: "ag-ws-input",
      value: root,
      placeholder: "/caminho/do/workspace",
      "aria-label": "Caminho do workspace",
    });
    const select = makeSelect(options, "", { class: "ag-ws-select", "aria-label": "Candidatos de workspace" });
    select.addEventListener("change", () => { if (select.value) input.value = select.value; });
    const saveBtn = h("button", {
      type: "button",
      class: "primary",
      disabled: saving,
      onclick: () => { saveWorkspace(input.value.trim()); },
    }, saving ? "Salvando…" : "Salvar workspace");

    const msg = r.wsErr
      ? h("div", { class: "ag-inline-warn bad", role: "alert" }, errMsg(r.wsErr))
      : (r.wsMsg ? h("div", { class: "ag-inline-ok", role: "status" }, r.wsMsg) : null);

    fill(reposUi.workspaceSlot,
      h("section", { class: "card ag-ws-card" },
        h("div", { class: "ag-ws-head" },
          h("div", null,
            h("h2", null, "Workspace"),
            h("div", { class: "muted small" }, "Pasta raiz onde os agentes executam e as issues home são criadas.")),
          h("span", { class: "spacer" }),
          h("a", { href: "/modules/agents", "data-link": "", class: "ag-link" }, "Configurar")),
        h("div", { class: "ag-ws-current" },
          h("span", { class: "ag-tool-k" }, "Workspace atual"),
          h("code", { class: "ag-path" }, root || "não detectado"),
          valid === false ? pill("inválido", "warn") : null),
        h("div", { class: "ag-ws-roots" },
          h("div", { class: "ag-meta-item" },
            h("span", { class: "ag-meta-k" }, "LOCAL"),
            h("code", { class: "ag-path" }, (ws && ws.local_root) || "—")),
          h("div", { class: "ag-meta-item" },
            h("span", { class: "ag-meta-k" }, "HML"),
            h("code", { class: "ag-path" }, (ws && ws.hml_root) || "—"))),
        h("div", { class: "ag-ws-form" },
          h("label", { class: "field" }, "Candidatos detectados", select),
          h("label", { class: "field" }, "Caminho do workspace", input),
          saveBtn),
        msg));
  }

  async function saveWorkspace(path) {
    const r = state.repos;
    if (r.savingWs) return;
    if (!path) {
      r.wsErr = new Error("Informe o caminho do workspace.");
      r.wsMsg = null;
      renderWorkspaceCard();
      return;
    }
    r.savingWs = true;
    r.wsErr = null;
    r.wsMsg = null;
    renderWorkspaceCard();
    try {
      const data = await ctx.api("/settings", { method: "PUT", body: { workspace_root: path } });
      if (!alive) return;
      if (data && data.status) {
        state.status = data.status;
        state.statusErr = null;
        state.statusLoading = false;
        paintToolbox();
      } else {
        await loadStatus();
      }
      if (!alive) return;
      r.savingWs = false;
      r.wsMsg = "Workspace salvo.";
      await loadRepos();
      if (alive) renderWorkspaceCard();
    } catch (err) {
      if (!alive) return;
      r.savingWs = false;
      r.wsErr = err;
      r.wsMsg = null;
      renderWorkspaceCard();
    }
  }

  function repoRow(repo) {
    const rp = repo || {};
    const r = state.repos;
    const label = rp.org ? `${rp.org}/${rp.name || ""}` : (rp.name || "repositório");
    const hasEnv = !!rp.has_env;
    const hasLocalVars = !!rp.has_local_vars;
    const removing = r.removing != null && String(r.removing) === String(rp.id);
    return h("article", { class: "ag-repo-row" },
      h("div", { class: "ag-repo-head" },
        h("strong", { class: "ag-repo-name" }, label),
        rp.source === "custom" ? pill("custom", "accent") : null,
        rp.branch ? h("span", { class: "ag-branch mono", title: "Branch atual" }, rp.branch) : null,
        h("span", { class: "spacer" }),
        h("button", {
          type: "button",
          class: "danger ag-repo-remove",
          disabled: removing,
          onclick: () => { removeRepo(rp); },
        }, removing ? "Removendo…" : "Remover")),
      h("div", { class: "ag-paths" },
        h("div", { class: "ag-path-row" },
          h("span", { class: "ag-tool-k" }, "LOCAL"),
          h("code", { class: "ag-path" }, rp.local_path || "—")),
        h("div", { class: "ag-path-row" },
          h("span", { class: "ag-tool-k" }, "HML"),
          h("code", { class: "ag-path" }, rp.hml_path || "—"))),
      h("div", { class: "ag-badges" },
        pill(`.env ${hasEnv ? "ok" : "falta"}`, hasEnv ? "ok" : "warn"),
        pill(`_localVars ${hasLocalVars ? "ok" : "falta"}`, hasLocalVars ? "ok" : "warn"),
        rp.is_git === false ? pill("não é git", "warn") : null));
  }

  function renderReposList() {
    if (!reposUi || !reposUi.listEl) return;
    const listEl = reposUi.listEl;
    const r = state.repos;
    if (!r.data) {
      if (r.err) {
        fill(listEl, errorBox(r.err, () => { loadRepos(); }));
      } else {
        fill(listEl, h("div", { class: "skeleton" }, "Carregando repositórios…"));
      }
      return;
    }
    const children = [];
    if (r.actionErr) {
      children.push(h("div", { class: "ag-inline-warn bad", role: "alert" }, errMsg(r.actionErr)));
    }
    const repos = Array.isArray(r.data.repos) ? r.data.repos : [];
    if (!repos.length) {
      children.push(h("div", { class: "ag-empty" }, "Nenhum repositório base cadastrado. Adicione um abaixo para usar LOCAL/HML."));
    } else {
      for (const repo of repos) children.push(repoRow(repo));
    }
    fill(listEl, ...children);
  }

  function updateRepoFormUi() {
    if (!reposUi || !reposUi.form) return;
    const { addBtn, formErrEl } = reposUi.form;
    const adding = !!state.repos.adding;
    addBtn.disabled = adding;
    addBtn.textContent = adding ? "Adicionando…" : "Adicionar";
    const err = state.repos.formErr;
    if (err) {
      formErrEl.textContent = errMsg(err);
      formErrEl.hidden = false;
    } else {
      formErrEl.textContent = "";
      formErrEl.hidden = true;
    }
  }

  function paintRepos() {
    if (!reposUi) return;
    renderWorkspaceCard();
    renderReposList();
    if (reposUi.scanBtn) {
      const scanning = !!state.repos.inFlight;
      reposUi.scanBtn.disabled = scanning;
      reposUi.scanBtn.textContent = scanning ? "Escaneando…" : "Escanear";
    }
    updateRepoFormUi();
  }

  function buildReposShell() {
    const workspaceSlot = h("div", { class: "ag-ws-slot" });
    const scanBtn = h("button", { type: "button", onclick: () => { loadRepos(); } }, "Escanear");
    const listEl = h("div", { class: "ag-repos-list" });

    const orgInput = h("input", { type: "text", placeholder: "org (opcional)", "aria-label": "Org (opcional)" });
    const nameInput = h("input", { type: "text", placeholder: "nome do repositório", "aria-label": "Nome do repositório" });
    const localInput = h("input", { type: "text", placeholder: "/caminho/local", "aria-label": "Caminho LOCAL" });
    const hmlInput = h("input", { type: "text", placeholder: "/caminho/hml (opcional)", "aria-label": "Caminho HML (opcional)" });
    const addBtn = h("button", { type: "button", class: "primary", onclick: () => { addRepo(); } }, "Adicionar");
    const formErrEl = h("div", { class: "ag-inline-warn bad", role: "alert", hidden: true });

    const form = h("form", {
      class: "card ag-add-form",
      onsubmit: (e) => { e.preventDefault(); addRepo(); },
    },
      h("h2", null, "Adicionar repositório base"),
      h("div", { class: "ag-form-grid" },
        h("label", { class: "field" }, "Org (opcional)", orgInput),
        h("label", { class: "field" }, "Nome", nameInput),
        h("label", { class: "field" }, "Caminho LOCAL", localInput),
        h("label", { class: "field" }, "Caminho HML (opcional)", hmlInput)),
      formErrEl,
      h("div", { class: "row ag-form-actions" }, h("span", { class: "spacer" }), addBtn));

    reposUi = {
      workspaceSlot,
      listEl,
      scanBtn,
      form: { orgInput, nameInput, localInput, hmlInput, addBtn, formErrEl },
    };
    fill(bodyEl, h("div", { class: "ag-tab-pane ag-repos" },
      workspaceSlot,
      h("section", { class: "card ag-repos-card" },
        h("div", { class: "ag-section-head" },
          h("h2", null, "Repositórios base"),
          h("span", { class: "spacer" }),
          scanBtn),
        listEl),
      form));
    paintRepos();
  }

  async function addRepo() {
    const r = state.repos;
    if (r.adding) return;
    const refs = reposUi && reposUi.form;
    if (!refs) return;
    const org = refs.orgInput.value.trim();
    const name = refs.nameInput.value.trim();
    const local = refs.localInput.value.trim();
    const hml = refs.hmlInput.value.trim();
    if (!name || !local) {
      r.formErr = new Error("Informe o nome e o caminho LOCAL do repositório.");
      updateRepoFormUi();
      return;
    }
    r.adding = true;
    r.formErr = null;
    updateRepoFormUi();
    try {
      const payload = { name, local_path: local };
      if (org) payload.org = org;
      if (hml) payload.hml_path = hml;
      const data = await ctx.api("/repos", { method: "POST", body: payload });
      if (!alive) return;
      r.adding = false;
      if (data) {
        r.data = data;
        r.loaded = true;
        r.err = null;
      }
      r.actionErr = null;
      r.formErr = null;
      refs.orgInput.value = "";
      refs.nameInput.value = "";
      refs.localInput.value = "";
      refs.hmlInput.value = "";
      paintRepos();
    } catch (err) {
      if (!alive) return;
      r.adding = false;
      r.formErr = err;
      updateRepoFormUi();
    }
  }

  async function removeRepo(repo) {
    const r = state.repos;
    if (r.removing != null || !repo || repo.id == null) return;
    r.removing = repo.id;
    r.actionErr = null;
    renderReposList();
    try {
      const data = await ctx.api(`/repos?id=${encodeURIComponent(repo.id)}`, { method: "DELETE" });
      if (!alive) return;
      r.removing = null;
      if (data) {
        r.data = data;
        r.err = null;
      }
      r.actionErr = null;
    } catch (err) {
      if (!alive) return;
      r.removing = null;
      r.actionErr = err;
    }
    renderReposList();
  }

  async function loadRepos({ silent = false } = {}) {
    if (!alive) return;
    const r = state.repos;
    if (r.inFlight) return;
    r.inFlight = true;
    if (!silent) {
      r.loading = true;
      if (!r.data) r.err = null;
    }
    paintRepos();
    try {
      const data = await ctx.api("/repos");
      if (!alive) return;
      r.data = data || null;
      r.loaded = true;
      r.err = null;
      r.actionErr = null;
    } catch (err) {
      if (!alive) return;
      if (!r.data) r.err = err;
      else r.actionErr = err;
    } finally {
      r.inFlight = false;
      if (alive) {
        r.loading = false;
        paintRepos();
      }
    }
  }

  // --- abas e polling -------------------------------------------------------
  function clearTimers() {
    if (runListTimer) { clearInterval(runListTimer); runListTimer = null; }
    if (runDetailTimer) { clearInterval(runDetailTimer); runDetailTimer = null; }
    if (sessionsTimer) { clearInterval(sessionsTimer); sessionsTimer = null; }
    pollSignature = "";
  }

  function updatePolls() {
    if (!alive) { clearTimers(); return; }
    const hasActiveRuns = (state.runs.items || []).some((r) => r && r.status === "running");
    const wantRuns = state.tab === "runs" && hasActiveRuns;
    const wantDetail = state.tab === "runs"
      && state.selectedRunId != null
      && !!(state.detail && state.detail.run && state.detail.run.status === "running");
    const wantSessions = state.tab === "sessions";
    const selectedKey = state.selectedRunId == null ? "" : String(state.selectedRunId);
    const sig = `${wantRuns ? 1 : 0}|${wantDetail ? 1 : 0}|${wantSessions ? 1 : 0}|${selectedKey}`;
    if (sig === pollSignature) return;
    clearTimers();
    pollSignature = sig;

    if (wantRuns) {
      runListTimer = setInterval(() => {
        if (!alive || document.hidden) return;
        loadRuns({ silent: true });
      }, RUN_LIST_POLL_MS);
    }
    if (wantDetail) {
      runDetailTimer = setInterval(() => {
        if (!alive || document.hidden) return;
        if (state.selectedRunId != null) loadRunDetail(state.selectedRunId, { silent: true });
      }, RUN_DETAIL_POLL_MS);
    }
    if (wantSessions) {
      sessionsTimer = setInterval(() => {
        if (!alive || document.hidden) return;
        loadSessions({ silent: true });
      }, SESSIONS_POLL_MS);
    }
  }

  function onVisibility() {
    if (!alive || document.hidden) return;
    if (state.tab === "runs") {
      if ((state.runs.items || []).some((r) => r && r.status === "running")) loadRuns({ silent: true });
      if (state.selectedRunId && state.detail && state.detail.run && state.detail.run.status === "running") {
        loadRunDetail(state.selectedRunId, { silent: true });
      }
    } else if (state.tab === "sessions") {
      loadSessions({ silent: true });
    }
  }

  function renderTab(tab) {
    if (tab === "issues") buildIssuesShell();
    else if (tab === "runs") buildRunsShell();
    else if (tab === "repos") buildReposShell();
    else if (tab === "sessions") buildSessionsShell();
  }

  async function activateTab(tab, opts = {}) {
    if (!alive) return;
    if (!TABS.includes(tab)) tab = "issues";
    if (tab !== "issues") clearIssueDebounce();
    if (tab !== "runs") disposeDetailDom(true);
    state.tab = tab;
    if (tab === "runs" && state.selectedRunId != null) {
      if (!state.detail || String(state.detail.runId) !== String(state.selectedRunId)) {
        state.detail = makeEmptyDetail(state.selectedRunId);
      }
    }
    paintTabs();
    renderTab(tab);
    updatePolls();
    if (opts.load === false) return;

    const tasks = [];
    if (tab === "issues") {
      if ((!state.issues.loaded || opts.force) && !state.issues.loading) tasks.push(loadIssues());
    } else if (tab === "runs") {
      if ((!state.runs.loaded || opts.force) && !state.runs.inFlight) {
        tasks.push(loadRuns({ silent: !!state.runs.loaded && !opts.force }));
      }
      if (state.selectedRunId != null) {
        const d = state.detail;
        if (d && !d.inFlight && (!d.run || d.err || opts.force)) tasks.push(loadRunDetail(state.selectedRunId, { silent: !!d.run }));
      }
    } else if (tab === "repos") {
      if ((!state.repos.loaded || opts.force) && !state.repos.inFlight) tasks.push(loadRepos());
    } else if (tab === "sessions") {
      if ((!state.sessions.loaded || opts.force) && !state.sessions.inFlight) {
        tasks.push(loadSessions({ silent: !!state.sessions.loaded && !opts.force }));
      }
    }
    await Promise.allSettled(tasks);
  }

  function onRoute(event) {
    const raw = event && event.detail && event.detail.path != null ? String(event.detail.path) : "";
    const path = raw.replace(/\/+$/, "") || "/";
    if (path !== "/agents") stop();
  }

  function stop() {
    if (!alive) return;
    alive = false;
    clearIssueDebounce();
    clearTimers();
    disposeDetailDom(true);
    window.removeEventListener("easywork:route", onRoute);
    document.removeEventListener("visibilitychange", onVisibility);
    el.removeEventListener("ew-unmount", stop);
    closeModal();
    issuesUi = null;
    runsUi = null;
    reposUi = null;
    sessionsUi = null;
    if (activeStop === stop) activeStop = null;
  }

  el.addEventListener("ew-unmount", stop, { once: true });
  window.addEventListener("easywork:route", onRoute);
  document.addEventListener("visibilitychange", onVisibility);

  paintTabs();
  paintToolbox();
  renderTab(state.tab);
  activeStop = stop;
  updatePolls();

  // Carga inicial: status primeiro (agentes/workspace), depois a aba e o ?issue.
  await loadStatus();
  if (!alive) return;
  const initialTasks = [];
  if (state.tab === "issues") {
    if (!state.issues.loaded && !state.issues.loading) initialTasks.push(loadIssues());
  } else if (state.tab === "runs") {
    if (!state.runs.loaded && !state.runs.inFlight) initialTasks.push(loadRuns());
    if (state.selectedRunId != null) {
      const d = state.detail;
      if (d && !d.inFlight) initialTasks.push(loadRunDetail(state.selectedRunId));
    }
  } else if (state.tab === "sessions") {
    if (!state.sessions.loaded && !state.sessions.inFlight) initialTasks.push(loadSessions());
  }
  if (state.focus) initialTasks.push(loadFocusIssue());
  await Promise.allSettled(initialTasks);
}
