// Painel lateral (drawer) com detalhe e historico de uma issue do GitHub.
// Tudo em DOM (nunca innerHTML); o board continua visivel e clicavel atras.

import { api, errorView, h, md } from "/web/ui.js";

const CSS_ID = "issue-viewer-css";
const CSS_HREF = "/modules/issue-viewer/ui/viewer.css";
const ISSUE_PATH = /^\/([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)\/issues\/(\d+)\/?$/;
const SVG_NS = "http://www.w3.org/2000/svg";

// Redimensionamento horizontal do drawer (borda esquerda).
const WIDTH_KEY = "easywork.issueViewer.width";
const MIN_WIDTH = 360;
const MAX_WIDTH_VW = 0.85; // nunca maior que a viewport
const DEFAULT_WIDTH_MAX = 560; // igual ao min(560px, 46vw) do CSS
const DEFAULT_WIDTH_VW = 0.46;
const WIDTH_STEP = 24;
const NARROW_QUERY = "(max-width: 700px)";

const TONES = {
  labeled: "accent",
  unlabeled: "warn",
  assigned: "accent",
  unassigned: "warn",
  closed: "bad",
  reopened: "ok",
  renamed: "accent",
  milestoned: "accent",
  demilestoned: "warn",
  cross_referenced: "",
  referenced: "",
  connected: "ok",
  disconnected: "warn",
};

const ASSOC = {
  OWNER: "dono",
  MEMBER: "membro",
  COLLABORATOR: "colaborador",
  CONTRIBUTOR: "contribuidor",
  FIRST_TIME_CONTRIBUTOR: "1a contribuicao",
  MANNEQUIN: "mannequin",
  NONE: "",
};

let installed = false;
let active = null;
let closing = null;
let serial = 0;
let moduleEnabled = true;

function motionEnabled() {
  return document.documentElement.classList.contains("ew-motion")
    && !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

function ensureCss() {
  if (document.getElementById(CSS_ID)) return;
  const link = document.createElement("link");
  link.id = CSS_ID;
  link.rel = "stylesheet";
  link.href = CSS_HREF;
  document.head.append(link);
}

function viewportWidth() {
  return window.innerWidth || document.documentElement.clientWidth || 0;
}

function narrowScreen() {
  try {
    if (typeof window.matchMedia === "function") return window.matchMedia(NARROW_QUERY).matches;
  } catch { /* matchMedia indisponivel */ }
  return viewportWidth() <= 700;
}

function widthCeiling() {
  return Math.max(MIN_WIDTH, Math.floor(viewportWidth() * MAX_WIDTH_VW));
}

function defaultWidth() {
  return Math.min(DEFAULT_WIDTH_MAX, Math.round(viewportWidth() * DEFAULT_WIDTH_VW));
}

function clampWidth(px) {
  const n = Number(px);
  const base = Number.isFinite(n) && n > 0 ? n : defaultWidth();
  return Math.round(Math.min(Math.max(base, MIN_WIDTH), widthCeiling()));
}

function readWidth() {
  try {
    const raw = window.localStorage.getItem(WIDTH_KEY);
    if (raw == null) return null;
    const n = Number(raw);
    return Number.isFinite(n) && n > 0 ? n : null;
  } catch {
    return null;
  }
}

function writeWidth(px) {
  try { window.localStorage.setItem(WIDTH_KEY, String(Math.round(px))); } catch { /* sem storage */ }
}

// Aplica a largura preferida respeitando a viewport; em telas estreitas o CSS
// volta a mandar (100vw) e o handle fica desabilitado.
function applyWidth(drawer, state) {
  if (!drawer || !state) return;
  const width = clampWidth(state.preferred);
  state.width = width;
  if (state.handle) {
    state.handle.setAttribute("aria-valuenow", String(width));
    state.handle.setAttribute("aria-valuemax", String(widthCeiling()));
  }
  if (narrowScreen()) {
    drawer.style.removeProperty("width");
    return;
  }
  drawer.style.width = `${width}px`;
}

function bindResize(drawer, state) {
  const handle = state.handle;
  let drag = null;

  const finish = (pointerId) => {
    if (!drag || (pointerId != null && drag.pointerId !== pointerId)) return;
    drag = null;
    document.body.classList.remove("iv-resizing");
    drawer.classList.remove("iv-resizing");
    state.preferred = state.width;
    writeWidth(state.width);
  };

  const onPointerDown = (event) => {
    if (drag || narrowScreen()) return;
    if (event.button != null && event.button !== 0) return;
    event.preventDefault(); // evita selecao de texto durante o arrasto
    try { handle.focus(); } catch { /* foco indisponivel */ }
    drag = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startWidth: drawer.getBoundingClientRect().width,
    };
    try { handle.setPointerCapture(event.pointerId); } catch { /* sem captura */ }
    document.body.classList.add("iv-resizing");
    drawer.classList.add("iv-resizing");
  };

  const onPointerMove = (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    event.preventDefault();
    // Arrastar para a esquerda aumenta a largura do drawer.
    state.preferred = drag.startWidth + (drag.startX - event.clientX);
    applyWidth(drawer, state);
  };

  const onPointerUp = (event) => {
    if (!drag || event.pointerId !== drag.pointerId) return;
    try { handle.releasePointerCapture(event.pointerId); } catch { /* ja liberado */ }
    finish(event.pointerId);
  };

  const onPointerCancel = (event) => finish(event.pointerId);

  const onKeyDown = (event) => {
    if (narrowScreen()) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    event.stopPropagation();
    const delta = event.key === "ArrowLeft" ? WIDTH_STEP : -WIDTH_STEP;
    state.preferred = clampWidth(state.width + delta);
    applyWidth(drawer, state);
    writeWidth(state.width);
  };

  const onWindowResize = () => applyWidth(drawer, state);

  handle.addEventListener("pointerdown", onPointerDown);
  handle.addEventListener("pointermove", onPointerMove);
  handle.addEventListener("pointerup", onPointerUp);
  handle.addEventListener("pointercancel", onPointerCancel);
  handle.addEventListener("keydown", onKeyDown);
  window.addEventListener("resize", onWindowResize);

  return () => {
    finish(null);
    document.body.classList.remove("iv-resizing");
    drawer.classList.remove("iv-resizing");
    handle.removeEventListener("pointerdown", onPointerDown);
    handle.removeEventListener("pointermove", onPointerMove);
    handle.removeEventListener("pointerup", onPointerUp);
    handle.removeEventListener("pointercancel", onPointerCancel);
    handle.removeEventListener("keydown", onKeyDown);
    window.removeEventListener("resize", onWindowResize);
  };
}

function issueFromLink(href) {
  let url;
  try {
    url = new URL(href, location.href);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.hostname !== "github.com") return null;
  const m = url.pathname.match(ISSUE_PATH);
  if (!m) return null;
  const number = Number(m[3]);
  if (!(number > 0 && number < 10000000)) return null;
  return { repo: `${m[1]}/${m[2]}`, number };
}

function safeHttps(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && (u.hostname === "github.com" || u.hostname.endsWith(".github.com")) ? u.href : "";
  } catch {
    return "";
  }
}

function avatarAllowed(url) {
  try {
    const u = new URL(url);
    if (u.protocol !== "https:") return false;
    const host = u.hostname.toLowerCase();
    return host === "github.com" || host === "githubusercontent.com" || host.endsWith(".githubusercontent.com");
  } catch {
    return false;
  }
}

function avatar(h, person, size = 20) {
  const url = person && avatarAllowed(person.avatar_url || "") ? person.avatar_url : "";
  if (!url) {
    const initial = String((person && person.login) || "?").slice(0, 1).toUpperCase();
    return h("span", { class: "iv-avatar iv-avatar-fallback", "aria-hidden": "true" }, initial);
  }
  return h("img", {
    class: "iv-avatar",
    src: url,
    alt: "",
    width: size,
    height: size,
    loading: "lazy",
    referrerpolicy: "no-referrer",
  });
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
}

function statePill(h, state, reason) {
  const s = String(state || "").toLowerCase();
  if (s === "open") return h("span", { class: "pill ok" }, "Aberta");
  if (s === "closed") {
    const label = reason === "NOT_PLANNED" ? "Fechada (nao planejada)" : "Fechada";
    return h("span", { class: "pill bad" }, label);
  }
  return h("span", { class: "pill" }, s || "desconhecido");
}

function prStatePill(h, state) {
  const s = String(state || "").toLowerCase();
  if (s === "open") return h("span", { class: "pill ok" }, "Aberto");
  if (s === "merged") return h("span", { class: "pill accent" }, "Mergeado");
  if (s === "closed") return h("span", { class: "pill bad" }, "Fechado");
  return h("span", { class: "pill" }, s || "?");
}

function externalLink(h, url, label, cls = "") {
  return h("a", {
    href: url,
    target: "_blank",
    rel: "noopener",
    class: cls,
    "data-iv-external": "",
  }, label);
}

function labelChip(h, label) {
  const color = /^[0-9a-fA-F]{6}$/.test(label.color || "") ? `#${label.color}` : "#8b93a7";
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "iv-label-dot");
  svg.setAttribute("viewBox", "0 0 10 10");
  svg.setAttribute("aria-hidden", "true");
  const circle = document.createElementNS(SVG_NS, "circle");
  circle.setAttribute("cx", "5");
  circle.setAttribute("cy", "5");
  circle.setAttribute("r", "5");
  circle.setAttribute("fill", color);
  svg.append(circle);
  return h("span", { class: "iv-label" }, svg, label.name || "");
}

function personChip(h, person) {
  return h("span", { class: "iv-person" }, avatar(h, person, 18), h("span", null, `@${(person && person.login) || "ghost"}`));
}

function metaRow(h, key, value) {
  return h("div", { class: "iv-meta-row" },
    h("span", { class: "iv-meta-k" }, key),
    h("div", { class: "iv-meta-v" }, value));
}

function section(h, title, ...kids) {
  return h("section", { class: "iv-section" }, h("h3", null, title), ...kids);
}

function skeleton(h) {
  return h("div", { class: "iv-skel", "aria-busy": "true" },
    h("span", { class: "muted small" }, "Carregando issue..."),
    ...[1, 2, 3, 4, 5].map(() => h("div", { class: "iv-skel-line" })));
}

function prCard(h, pr) {
  const refs = [];
  if (pr.head_ref) refs.push(h("code", null, pr.head_ref));
  if (pr.head_ref && pr.base_ref) refs.push(" → ");
  if (pr.base_ref) refs.push(h("code", null, pr.base_ref));
  return h("article", { class: "iv-pr" },
    h("div", { class: "iv-pr-head" },
      h("strong", null, `#${pr.number}`),
      prStatePill(h, pr.state),
      h("span", { class: "spacer" }),
      safeHttps(pr.url) ? externalLink(h, pr.url, "Ver PR", "small") : null),
    pr.title ? h("div", { class: "iv-pr-title" }, pr.title) : null,
    refs.length ? h("div", { class: "iv-refs" }, ...refs) : null,
    pr.author ? h("div", { class: "muted small" }, `por @${pr.author}`) : null);
}

function commentNode(h, comment) {
  const assoc = ASSOC[comment.author_association] || "";
  return h("article", { class: "iv-comment" },
    h("div", { class: "iv-c-head" },
      avatar(h, comment.author, 20),
      h("strong", null, `@${(comment.author && comment.author.login) || "ghost"}`),
      assoc ? h("span", { class: "pill" }, assoc) : null,
      h("span", { class: "spacer" }),
      h("span", { class: "muted small", title: comment.created_at || "" }, fmtDate(comment.created_at)),
      safeHttps(comment.url) ? externalLink(h, comment.url, "ver", "small") : null),
    md(comment.body || ""));
}

function eventNode(h, event) {
  const tone = TONES[event.type] || "";
  const url = safeHttps(event.url || "");
  return h("div", { class: "iv-event" },
    h("span", { class: `iv-ev-dot ${tone}`.trim(), "aria-hidden": "true" }),
    h("div", { class: "iv-ev-body" },
      h("div", { class: "iv-ev-line" },
        avatar(h, event.actor, 16),
        h("strong", null, `@${(event.actor && event.actor.login) || "ghost"}`),
        " ",
        event.summary || "",
        url ? h("a", { href: url, target: "_blank", rel: "noopener", class: "small" }, " abrir") : null),
      h("div", { class: "muted small", title: event.at || "" }, fmtDate(event.at))));
}

function historyItems(data) {
  const items = [];
  for (const c of data.comments || []) {
    items.push({ kind: "comment", at: Date.parse(c.created_at) || 0, data: c });
  }
  for (const ev of data.timeline || []) {
    items.push({ kind: "event", at: Date.parse(ev.at) || 0, data: ev });
  }
  items.sort((a, b) => a.at - b.at);
  return items;
}

function render(data, body) {
  const issue = data.issue || {};
  const labels = data.labels || [];
  const assignees = data.assignees || [];
  const reviewers = data.reviewers || [];
  const branches = data.branches || [];
  const prs = data.pull_requests || [];
  const history = historyItems(data);

  const meta = h("div", { class: "iv-meta" },
    metaRow(h, "Estado", statePill(h, issue.state, issue.state_reason)),
    labels.length ? metaRow(h, "Labels", h("div", { class: "iv-labels" }, ...labels.map((l) => labelChip(h, l)))) : null,
    assignees.length ? metaRow(h, "Responsaveis", h("div", { class: "iv-people" }, ...assignees.map((p) => personChip(h, p)))) : null,
    reviewers.length ? metaRow(h, "Revisores", h("div", { class: "iv-people" }, ...reviewers.map((p) => personChip(h, p)))) : null,
    metaRow(h, "Milestone", issue.milestone || h("span", { class: "muted" }, "nenhum")),
    metaRow(h, "Criada", fmtDate(issue.created_at) || "—"),
    metaRow(h, "Atualizada", fmtDate(issue.updated_at) || "—"),
    issue.closed_at ? metaRow(h, "Fechada", fmtDate(issue.closed_at)) : null);

  const head = h("div", { class: "iv-head" },
    h("h2", { class: "iv-title", id: "iv-title" },
      h("span", { class: "iv-num" }, `#${issue.number}`), " ", issue.title || "(sem titulo)"),
    h("div", { class: "iv-head-row" },
      statePill(h, issue.state, issue.state_reason),
      safeHttps(issue.url) ? externalLink(h, issue.url, "Abrir no GitHub", "small") : null));

  body.replaceChildren(
    head,
    meta,
    section(h, "Branches",
      branches.length
        ? h("div", { class: "iv-chips" }, ...branches.map((b) => h("code", { class: "iv-chip" }, b)))
        : h("div", { class: "muted small" }, "Nenhuma branch vinculada.")),
    section(h, "Pull requests",
      prs.length
        ? h("div", { class: "iv-prs" }, ...prs.map((pr) => prCard(h, pr)))
        : h("div", { class: "muted small" }, "Nenhum PR vinculado.")),
    section(h, "Descricao",
      issue.body ? md(issue.body) : h("div", { class: "muted small" }, "Sem descricao.")),
    section(h, "Historico",
      history.length
        ? h("div", { class: "iv-history" }, ...history.map((item) =>
          item.kind === "comment" ? commentNode(h, item.data) : eventNode(h, item.data)))
        : h("div", { class: "muted small" }, "Sem historico ainda."),
      data.has_more ? h("div", { class: "iv-more" }, "Mostrando os primeiros 100 comentarios e eventos.") : null));
}

function close(restoreFocus = true) {
  if (!active) return;
  const old = active;
  active = null;
  if (old.cleanup) {
    try { old.cleanup(); } catch { /* ja removido */ }
  }

  const finish = () => {
    old.back.remove();
    old.drawer.remove();
    if (closing && closing.drawer === old.drawer) closing = null;
  };

  if (motionEnabled()) {
    old.back.classList.add("iv-closing");
    old.drawer.classList.add("iv-closing");
    if (closing) {
      clearTimeout(closing.timer);
      closing.back.remove();
      closing.drawer.remove();
    }
    closing = { back: old.back, drawer: old.drawer, timer: setTimeout(finish, 230) };
  } else {
    finish();
  }

  if (restoreFocus && old.lastFocus && old.lastFocus.isConnected) {
    try { old.lastFocus.focus(); } catch { /* elemento sumiu */ }
  }
}

function openDrawer(repo, number, link) {
  if (closing) {
    clearTimeout(closing.timer);
    closing.back.remove();
    closing.drawer.remove();
    closing = null;
  }
  if (active) close(false);
  const seq = ++serial;
  const back = h("div", { class: "iv-backdrop", "aria-hidden": "true" });
  const body = h("div", { class: "iv-body" });
  const closeBtn = h("button", {
    class: "iv-close",
    type: "button",
    "aria-label": "Fechar detalhe da issue",
    title: "Fechar (Esc)",
    onclick: () => close(true),
  }, "×");
  const resizeHandle = h("div", {
    class: "iv-resize",
    role: "separator",
    "aria-orientation": "vertical",
    "aria-label": "Redimensionar painel da issue (arraste ou use as setas esquerda e direita)",
    "aria-valuemin": String(MIN_WIDTH),
    "aria-controls": "iv-drawer",
    tabindex: "0",
    title: "Arraste para redimensionar",
  });
  const drawer = h("aside", {
    class: "iv-drawer",
    id: "iv-drawer",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "iv-title",
    tabindex: "-1",
  },
    h("div", { class: "iv-top" },
      h("span", { class: "iv-kicker" }, `${repo} · issue #${number}`),
      h("span", { class: "spacer" }),
      h("a", {
        class: "iv-agentes",
        href: `/agents?issue=${encodeURIComponent(repo)}&number=${encodeURIComponent(number)}`,
        "data-link": "",
        title: "Abrir no Agentes",
        onclick: (e) => {
          if (e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) close(false);
        },
      }, "Agentes"),
      closeBtn),
    body,
    resizeHandle);

  const saved = readWidth();
  active = {
    repo,
    number,
    drawer,
    body,
    back,
    handle: resizeHandle,
    width: 0,
    preferred: saved == null ? defaultWidth() : saved,
    cleanup: null,
    lastFocus: link || document.activeElement,
    seq,
  };
  document.body.append(back, drawer);
  applyWidth(drawer, active);
  active.cleanup = bindResize(drawer, active);
  try { closeBtn.focus(); } catch { /* foco indisponivel */ }

  const load = async () => {
    if (!active || active.seq !== seq) return;
    body.replaceChildren(skeleton(h));
    try {
      const data = await api(`/api/m/issue-viewer/issue?repo=${encodeURIComponent(repo)}&number=${number}`);
      if (!active || active.seq !== seq) return;
      render(data, body);
    } catch (err) {
      if (!active || active.seq !== seq) return;
      body.replaceChildren(
        errorView(err),
        h("div", { class: "iv-actions" },
          h("button", { class: "primary", type: "button", onclick: load }, "Tentar de novo")));
    }
  };
  load();
}

function trapTab(e) {
  if (!active) return;
  const focusable = [...active.drawer.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )].filter((el) => el.getClientRects().length > 0);
  if (!focusable.length) {
    e.preventDefault();
    active.drawer.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

export function installIssueViewer() {
  ensureCss();
  if (installed) return;
  installed = true;

  const publish = () => {
    if (moduleEnabled) {
      window.__ewIssueViewer = {
        open: (repo, number) => openDrawer(repo, String(number), null),
      };
    } else {
      delete window.__ewIssueViewer;
    }
  };
  publish();

  document.addEventListener("click", (e) => {
    if (!moduleEnabled || e.defaultPrevented || e.button !== 0) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a || a.hasAttribute("data-iv-external")) return;
    if (a.hasAttribute("data-link")) { close(false); return; }
    const target = issueFromLink(a.href);
    if (!target) return;
    e.preventDefault();
    openDrawer(target.repo, target.number, a);
  });

  document.addEventListener("keydown", (e) => {
    if (!active) return;
    if (e.key === "Escape") {
      e.preventDefault();
      close(true);
      return;
    }
    if (e.key === "Tab") trapTab(e);
  });

  window.addEventListener("popstate", () => close(false));
  window.addEventListener("easywork:modules", (event) => {
    const detail = event.detail || {};
    const mod = Array.isArray(detail.modules) ? detail.modules.find((m) => m.id === "issue-viewer") : null;
    moduleEnabled = !!(mod && mod.enabled && mod.submodules.some((s) => s.unit === "issue-viewer.viewer" && s.enabled));
    publish();
    if (!moduleEnabled) close(false);
  });
  window.addEventListener("easywork:issue-open", (event) => {
    const detail = event.detail || {};
    if (!moduleEnabled || !detail.repo || !detail.number) return;
    openDrawer(String(detail.repo), String(detail.number), null);
  });
}

installIssueViewer();
