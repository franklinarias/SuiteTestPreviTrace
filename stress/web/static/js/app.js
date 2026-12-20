/**
 * PreviTrace Performance & Resilience Console — App Shell, Hash Router, Theme & Topbar State.
 */

import { api, setUnauthorizedHandler } from "./api.js";
import { destroyAllCharts } from "./charts.js";
import { escapeHtml, fmtDuration, iconSvg, showToast } from "./ui.js";

import { renderOverview } from "./views/overview.js";
import { renderRunner } from "./views/runner.js";
import { renderResults } from "./views/results.js";
import { renderRunDetail } from "./views/runDetail.js";
import { renderCompare } from "./views/compare.js";
import { renderCatalog } from "./views/catalog.js";
import { renderConfig } from "./views/config.js";

const THEME_KEY = "pt_console_theme";
const SIDEBAR_KEY = "pt_console_sidebar_collapsed";

export const appState = {
  catalog: null,
  activeEnv: "local",
  targetUrl: "http://127.0.0.1:8000",
  activeJob: { status: "idle" },
  currentCleanup: null,
};

function applyTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  try {
    localStorage.setItem(THEME_KEY, next);
  } catch {
    // ignore
  }
  const btn = document.getElementById("theme-toggle-btn");
  if (btn) {
    btn.innerHTML = `${iconSvg(next === "dark" ? "sun" : "moon", 15)}<span class="theme-switch-label">${next === "dark" ? "Tema Claro" : "Tema Oscuro"}</span>`;
  }
}

function initTheme() {
  let saved = "light";
  try {
    saved = localStorage.getItem(THEME_KEY) || "light";
  } catch {
    saved = "light";
  }
  applyTheme(saved);
}

function initSidebar() {
  const shell = document.getElementById("app-shell");
  const toggleBtn = document.getElementById("sidebar-toggle-btn");
  if (!shell || !toggleBtn) return;

  try {
    if (localStorage.getItem(SIDEBAR_KEY) === "1") {
      shell.classList.add("sidebar-collapsed");
    }
  } catch {
    // ignore
  }

  toggleBtn.addEventListener("click", () => {
    shell.classList.toggle("sidebar-collapsed");
    try {
      localStorage.setItem(SIDEBAR_KEY, shell.classList.contains("sidebar-collapsed") ? "1" : "0");
    } catch {
      // ignore
    }
  });
}

function setBreadcrumb(title, sub = "") {
  const el = document.getElementById("topbar-breadcrumb");
  if (!el) return;
  if (sub) {
    el.innerHTML = `<span>${escapeHtml(title)}</span><span class="breadcrumb-sep">/</span><span class="breadcrumb-sub mono">${escapeHtml(sub)}</span>`;
  } else {
    el.textContent = title;
  }
}

function setActiveNav(routeKey) {
  document.querySelectorAll(".nav-item[data-route]").forEach((el) => {
    el.classList.toggle("active", el.getAttribute("data-route") === routeKey);
  });
}

function renderEnvBadge() {
  const badge = document.getElementById("topbar-env-badge");
  if (!badge) return;
  const envName = String(appState.activeEnv || "local").toUpperCase();
  const isLocal = envName === "LOCAL";
  badge.className = `badge ${isLocal ? "badge-info" : "badge-warn"}`;
  badge.textContent = `ENV: ${envName}`;
}

export async function refreshSutHealth() {
  const pill = document.getElementById("topbar-sut-health");
  if (!pill) return;
  const dot = pill.querySelector(".status-dot");
  const label = pill.querySelector(".sut-label");
  if (label) label.textContent = "Verificando SUT...";
  try {
    const res = await api.healthCheck(appState.targetUrl);
    if (res.ok) {
      if (dot) dot.className = "status-dot online";
      if (label) label.textContent = `SUT Online · ${res.latency_ms} ms`;
    } else {
      if (dot) dot.className = "status-dot offline";
      if (label) label.textContent = `SUT Offline (${res.status_code || "ERR"})`;
    }
  } catch {
    if (dot) dot.className = "status-dot offline";
    if (label) label.textContent = "SUT No disponible";
  }
}

export async function refreshActiveJobBadge() {
  const pill = document.getElementById("topbar-job-pill");
  if (!pill) return;
  try {
    const snap = await api.getActiveRun();
    appState.activeJob = snap;
    const dot = pill.querySelector(".status-dot");
    const label = pill.querySelector(".job-label");
    if (snap.status === "running") {
      const sc = (snap.metadata && snap.metadata.scenario) || snap.job_type || "JOB";
      if (dot) dot.className = "status-dot running";
      if (label) label.textContent = `Ejecutando ${sc} · ${fmtDuration(snap.elapsed_s)}`;
    } else {
      if (dot) dot.className = "status-dot";
      if (label) label.textContent = "Idle";
    }
  } catch {
    // ignore transient errors
  }
}

async function loadCatalogState() {
  try {
    const cat = await api.getCatalog();
    appState.catalog = cat;
    const creds = cat.credentials_status || {};
    if (creds.has_demo_key && cat.environments && cat.environments.demo) {
      appState.activeEnv = "demo";
      appState.targetUrl = cat.environments.demo.target_url || appState.targetUrl;
    } else if (cat.environments && cat.environments.local) {
      appState.activeEnv = "local";
      appState.targetUrl = cat.environments.local.target_url || appState.targetUrl;
    }
    renderEnvBadge();
    refreshSutHealth();
  } catch (err) {
    if (err.status !== 401) {
      showToast(`No se pudo cargar el catálogo: ${err.message}`, "warn");
    }
  }
}

function parseRoute() {
  const raw = (window.location.hash || "#/overview").replace(/^#\/?/, "");
  const [pathPart, queryPart] = raw.split("?");
  const segments = pathPart.split("/").filter(Boolean);
  const params = new URLSearchParams(queryPart || "");
  return { segments, params };
}

async function route() {
  if (typeof appState.currentCleanup === "function") {
    try {
      appState.currentCleanup();
    } catch {
      // ignore
    }
    appState.currentCleanup = null;
  }
  destroyAllCharts();

  const container = document.getElementById("workspace-view");
  if (!container) return;

  const { segments, params } = parseRoute();
  const root = segments[0] || "overview";

  if (root === "overview") {
    setActiveNav("overview");
    setBreadcrumb("Resumen Ejecutivo");
    appState.currentCleanup = await renderOverview(container, appState);
  } else if (root === "runner") {
    setActiveNav("runner");
    setBreadcrumb("Ejecutar Prueba");
    appState.currentCleanup = await renderRunner(container, appState, params);
  } else if (root === "results" && segments[1]) {
    const runId = decodeURIComponent(segments[1]);
    setActiveNav("results");
    setBreadcrumb("Resultados", runId);
    appState.currentCleanup = await renderRunDetail(container, appState, runId);
  } else if (root === "results") {
    setActiveNav("results");
    setBreadcrumb("Explorador de Resultados");
    appState.currentCleanup = await renderResults(container, appState);
  } else if (root === "compare") {
    setActiveNav("compare");
    setBreadcrumb("Comparar (A vs B)");
    appState.currentCleanup = await renderCompare(container, appState, params);
  } else if (root === "catalog") {
    setActiveNav("catalog");
    setBreadcrumb("Catálogo de Escenarios");
    appState.currentCleanup = await renderCatalog(container, appState);
  } else if (root === "config") {
    setActiveNav("config");
    setBreadcrumb("Configuración y Credenciales");
    appState.currentCleanup = await renderConfig(container, appState);
  } else {
    window.location.hash = "#/overview";
  }
}

function showAuthGate() {
  const modal = document.getElementById("auth-modal");
  if (modal) modal.classList.remove("hidden");
}

function hideAuthGate() {
  const modal = document.getElementById("auth-modal");
  if (modal) modal.classList.add("hidden");
}

async function initAuth() {
  setUnauthorizedHandler(showAuthGate);
  const form = document.getElementById("auth-login-form");
  if (form) {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("auth-token-input");
      const errEl = document.getElementById("auth-error-msg");
      if (!input) return;
      try {
        await api.authLogin(input.value.trim());
        input.value = "";
        if (errEl) errEl.textContent = "";
        hideAuthGate();
        await loadCatalogState();
        await route();
      } catch (err) {
        if (errEl) errEl.textContent = err.message || "Token inválido.";
      }
    });
  }

  try {
    const st = await api.authStatus();
    if (st.auth_enabled && !st.authenticated) {
      showAuthGate();
      return false;
    }
  } catch {
    // proceed
  }
  return true;
}

async function bootstrap() {
  initTheme();
  initSidebar();

  const themeBtn = document.getElementById("theme-toggle-btn");
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const current = document.documentElement.getAttribute("data-theme") || "light";
      applyTheme(current === "dark" ? "light" : "dark");
      route();
    });
  }

  const sutBtn = document.getElementById("topbar-sut-health");
  if (sutBtn) {
    sutBtn.addEventListener("click", () => refreshSutHealth());
  }

  const jobBtn = document.getElementById("topbar-job-pill");
  if (jobBtn) {
    jobBtn.addEventListener("click", () => {
      window.location.hash = "#/runner";
    });
  }

  window.addEventListener("hashchange", () => {
    route();
  });

  const authed = await initAuth();
  if (authed) {
    await loadCatalogState();
    await refreshActiveJobBadge();
    await route();
  }

  window.setInterval(() => {
    refreshActiveJobBadge();
  }, 5000);
}

bootstrap();
