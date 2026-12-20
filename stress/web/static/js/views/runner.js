/**
 * Live Test Runner view (#/runner):
 * 2-column layout: Guided configuration (1-click presets, progressive disclosure,
 * remote safety guardrails) + Live SSE Monitor (status, mini live chart, filtered console).
 */

import { api } from "../api.js";
import { createChart, PALETTE } from "../charts.js";
import {
  confirmModal,
  escapeHtml,
  fmtDuration,
  fmtMs,
  fmtNum,
  iconSvg,
  showToast,
  statusBadgeHtml,
} from "../ui.js";

const PRESETS = [
  { id: "S01", label: "Smoke Rápido (S01)", env: "local", tag: "smoke-ui" },
  { id: "S18", label: "Validación Piloto (S18)", env: "demo", tag: "demo-check" },
  { id: "S04", label: "Pico 30 TPS (S04)", env: "local", level: "L3", tag: "peak-30tps" },
  { id: "S06", label: "Breakpoint (S06)", env: "local", tag: "breakpoint" },
  { id: "S08", label: "Black Friday Spike (S08)", env: "local", tag: "spike-bf" },
];

function isLocalUrl(url) {
  const u = String(url || "").toLowerCase();
  return !u || u.includes("127.0.0.1") || u.includes("localhost");
}

export async function renderRunner(container, appState, params) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando ejecutor de pruebas...</div></div>`;

  let cat = appState.catalog;
  if (!cat) {
    try {
      cat = await api.getCatalog();
      appState.catalog = cat;
    } catch (err) {
      container.innerHTML = `<div class="banner banner-fail">Error al cargar catálogo: ${escapeHtml(err.message)}</div>`;
      return;
    }
  }

  const envs = cat.environments || {};
  const scenarios = Object.values(cat.scenarios || {});
  const levels = Object.keys(cat.levels || {});
  const sloNames = Object.keys(cat.slos || {});
  const initialScenario = params.get("preset") || params.get("scenario") || "S01";
  const defaultEnv = (initialScenario === "S18" && envs.demo) ? "demo" : (envs[appState.activeEnv] ? appState.activeEnv : "local");

  container.innerHTML = `
    <div class="stack-md">
      <div class="section-header">
        <div>
          <h1 class="section-title">Ejecutor de Pruebas en Vivo</h1>
          <p class="section-desc">Configuración guiada con presets corporativos, guardrails de seguridad y monitoreo SSE.</p>
        </div>
        <div class="row-gap">
          ${PRESETS.map((p) => `
            <button class="btn btn-secondary btn-sm runner-preset-btn" type="button" data-preset="${escapeHtml(p.id)}">
              ${escapeHtml(p.label)}
            </button>
          `).join("")}
        </div>
      </div>

      <div class="runner-grid">
        <!-- Left Column: Guided Configuration Form -->
        <form id="runner-form" class="card">
          <div class="card-header">
            <h2 class="card-title">Parámetros de Ejecución</h2>
          </div>
          <div class="card-body stack-md">
            <!-- Section 1: Basic -->
            <div class="form-grid">
              <div class="form-field">
                <label class="form-label" for="run-env">Entorno</label>
                <select id="run-env" class="form-select">
                  ${Object.keys(envs).map((k) => `<option value="${escapeHtml(k)}" ${k === defaultEnv ? "selected" : ""}>${escapeHtml(k)}</option>`).join("")}
                </select>
              </div>
              <div class="form-field">
                <label class="form-label" for="run-scenario">Escenario</label>
                <select id="run-scenario" class="form-select">
                  ${scenarios.map((sc) => `<option value="${escapeHtml(sc.id)}" ${sc.id === initialScenario ? "selected" : ""}>${escapeHtml(sc.id)} — ${escapeHtml(sc.name)}</option>`).join("")}
                </select>
              </div>
              <div class="form-field full">
                <div id="run-scenario-card" style="padding:10px 12px;border-radius:var(--radius-sm);background:var(--bg-subtle);border:1px solid var(--border);font-size:12.5px;"></div>
              </div>
              <div class="form-field full">
                <label class="form-label" for="run-tag">Tag de Ejecución (opcional)</label>
                <input id="run-tag" class="form-input mono" type="text" placeholder="ej. release-2.4-baseline" />
              </div>
            </div>

            <!-- Section 2: Load & Scale (Collapsible) -->
            <details open>
              <summary class="form-label" style="cursor:pointer;margin-bottom:10px;">Carga y Escala</summary>
              <div class="form-grid">
                <div class="form-field">
                  <label class="form-label" for="run-level">Nivel (override)</label>
                  <select id="run-level" class="form-select">
                    <option value="">Por defecto del escenario</option>
                    ${levels.map((lv) => `<option value="${escapeHtml(lv)}">${escapeHtml(lv)}</option>`).join("")}
                  </select>
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-slo">Perfil SLO</label>
                  <select id="run-slo" class="form-select">
                    <option value="">Por defecto del entorno</option>
                    ${sloNames.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("")}
                  </select>
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-tps">TPS Objetivo</label>
                  <input id="run-tps" class="form-input mono" type="number" step="0.5" min="0.5" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-users">Usuarios</label>
                  <input id="run-users" class="form-input mono" type="number" min="1" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-duration">Duración (s)</label>
                  <input id="run-duration" class="form-input mono" type="number" min="5" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-workers">Workers Locust</label>
                  <input id="run-workers" class="form-input mono" type="number" min="1" max="64" value="1" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-level-from">Escalera Desde</label>
                  <select id="run-level-from" class="form-select">
                    <option value="">—</option>
                    ${levels.map((lv) => `<option value="${escapeHtml(lv)}">${escapeHtml(lv)}</option>`).join("")}
                  </select>
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-level-to">Escalera Hasta</label>
                  <select id="run-level-to" class="form-select">
                    <option value="">—</option>
                    ${levels.map((lv) => `<option value="${escapeHtml(lv)}">${escapeHtml(lv)}</option>`).join("")}
                  </select>
                </div>
              </div>
            </details>

            <!-- Section 3: SUT Tuning & Advanced -->
            <details>
              <summary class="form-label" style="cursor:pointer;margin-bottom:10px;">SUT Tuning y Opciones Avanzadas</summary>
              <div class="form-grid">
                <div class="form-field">
                  <label class="form-label" for="run-fraud-ratio">Fraud Ratio (0..1)</label>
                  <input id="run-fraud-ratio" class="form-input mono" type="number" step="0.01" min="0" max="1" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-tenants">Tenants</label>
                  <input id="run-tenants" class="form-input mono" type="number" min="1" max="50" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-step-duration">Step Duration (s)</label>
                  <input id="run-step-duration" class="form-input mono" type="number" min="5" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-sut-workers">SUT Workers</label>
                  <input id="run-sut-workers" class="form-input mono" type="number" min="1" max="16" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-sut-pool">SUT DB Pool</label>
                  <input id="run-sut-pool" class="form-input mono" type="number" min="1" max="128" placeholder="auto" />
                </div>
                <div class="form-field">
                  <label class="form-label" for="run-ml-timeout">ML Timeout (ms)</label>
                  <input id="run-ml-timeout" class="form-input mono" type="number" min="1" placeholder="auto" />
                </div>
                <div class="form-field full">
                  <label class="form-label" for="run-target-override">Target URL Override (opcional)</label>
                  <input id="run-target-override" class="form-input mono" type="url" placeholder="http://127.0.0.1:8000" />
                </div>
                <div class="form-field full">
                  <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer;">
                    <input id="run-manage-sut" type="checkbox" />
                    <span>Gestionar ciclo de vida del SUT localmente (<code>--manage-sut</code>)</span>
                  </label>
                </div>
              </div>
            </details>

            <!-- Section 4: Remote Safety Guardrail -->
            <div id="run-safety-guardrail" class="banner banner-warn hidden">
              <div style="flex:1;" class="stack-md">
                <div style="font-weight:700;">Guardrail de Seguridad — Host Remoto Detectado</div>
                <div id="run-safety-target-msg" style="font-size:12.5px;"></div>
                <label style="display:flex;align-items:center;gap:8px;font-size:12.5px;cursor:pointer;">
                  <input id="run-allow-prod" type="checkbox" />
                  <span>Confirmo ejecución controlada contra host remoto (<code>--allow-prod</code>)</span>
                </label>
                <div class="form-field">
                  <label class="form-label" for="run-confirm-tenant">Tenant UUID de confirmación (si aplica)</label>
                  <input id="run-confirm-tenant" class="form-input mono" type="text" placeholder="00000000-0000-0000-0000-000000000001" />
                </div>
              </div>
            </div>

            <div class="row-gap" style="justify-content:flex-end;">
              <button id="run-start-btn" class="btn btn-primary" type="submit">
                ${iconSvg("play", 14)} Iniciar Prueba
              </button>
            </div>
          </div>
        </form>

        <!-- Right Column: Live SSE Monitor -->
        <div class="stack-md">
          <div class="card">
            <div class="card-header">
              <div class="row-gap">
                <h2 class="card-title">Monitor en Vivo (SSE)</h2>
                <span id="live-status-badge">${statusBadgeHtml("IDLE")}</span>
                <span id="live-elapsed" class="mono" style="font-size:12px;color:var(--text-muted);">0s</span>
              </div>
              <button id="live-stop-btn" class="btn btn-danger btn-sm" type="button" disabled>Detener Prueba</button>
            </div>
            <div class="card-body stack-md">
              <div class="grid-3">
                <div class="kpi-card">
                  <div class="kpi-label">TPS Live</div>
                  <div id="live-kpi-rps" class="kpi-value">—</div>
                  <div id="live-kpi-users" class="kpi-meta">Usuarios: —</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">p95 / p99 Live</div>
                  <div id="live-kpi-p99" class="kpi-value">—</div>
                  <div id="live-kpi-p95" class="kpi-meta">p95: —</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Requests / Fallos</div>
                  <div id="live-kpi-reqs" class="kpi-value">—</div>
                  <div id="live-kpi-fails" class="kpi-meta">Fallos: 0</div>
                </div>
              </div>

              <div class="chart-box-sm">
                <canvas id="live-metrics-chart"></canvas>
              </div>

              <div id="live-finished-banner" class="banner banner-pass hidden">
                <div style="flex:1;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
                  <span id="live-finished-text">Ejecución completada.</span>
                  <a id="live-open-detail-link" class="btn btn-primary btn-sm" href="#/results">Abrir Reporte Detallado</a>
                </div>
              </div>
            </div>
          </div>

          <!-- Monospace Live Console -->
          <div class="card">
            <div class="card-header">
              <h3 class="card-title">Consola de Ejecución</h3>
              <div class="row-gap">
                <select id="live-log-filter" class="form-select" style="width:150px;padding:4px 8px;font-size:12px;">
                  <option value="all">Todos los logs</option>
                  <option value="warn">Solo Warnings/Errors</option>
                </select>
                <label style="display:flex;align-items:center;gap:5px;font-size:12px;cursor:pointer;">
                  <input id="live-autoscroll" type="checkbox" checked /> Autoscroll
                </label>
                <button id="live-copy-log" class="btn btn-secondary btn-sm" type="button">Copiar</button>
                <button id="live-clear-log" class="btn btn-ghost btn-sm" type="button">Limpiar</button>
              </div>
            </div>
            <div class="card-body" style="padding:10px;">
              <div id="live-console" class="console-box">Esperando ejecución...</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  `;

  // ── Form Helpers & Guardrail ────────────────────────────────────────────
  const envSel = container.querySelector("#run-env");
  const scSel = container.querySelector("#run-scenario");
  const scCard = container.querySelector("#run-scenario-card");
  const targetOverride = container.querySelector("#run-target-override");
  const guardrailEl = container.querySelector("#run-safety-guardrail");
  const guardrailMsg = container.querySelector("#run-safety-target-msg");
  const startBtn = container.querySelector("#run-start-btn");
  const stopBtn = container.querySelector("#live-stop-btn");

  function updateScenarioCard() {
    const sc = scenarios.find((s) => s.id === scSel.value);
    if (!sc) {
      scCard.textContent = "";
      return;
    }
    const lvl = sc.level_from ? `${sc.level_from} -> ${sc.level_to}` : sc.level;
    scCard.innerHTML = `
      <div style="font-weight:600;margin-bottom:2px;">${escapeHtml(sc.name)}</div>
      <div style="color:var(--text-secondary);">${escapeHtml(sc.description || "")}</div>
      <div class="row-gap" style="margin-top:6px;">
        <span class="badge badge-neutral mono">Mix: ${escapeHtml(sc.mix)}</span>
        <span class="badge badge-neutral mono">Shape: ${escapeHtml(sc.shape)}</span>
        <span class="badge badge-neutral mono">Nivel: ${escapeHtml(lvl)}</span>
      </div>
    `;
  }

  function updateSafetyGuardrail() {
    const envObj = envs[envSel.value] || {};
    const effectiveUrl = targetOverride.value.trim() || envObj.target_url || "";
    const remote = !isLocalUrl(effectiveUrl);
    guardrailEl.classList.toggle("hidden", !remote);
    if (remote) {
      guardrailMsg.textContent = `Destino remoto: ${effectiveUrl}. Verifica credenciales y confirma antes de ejecutar.`;
    }
  }

  envSel.addEventListener("change", updateSafetyGuardrail);
  targetOverride.addEventListener("input", updateSafetyGuardrail);
  scSel.addEventListener("change", updateScenarioCard);
  updateScenarioCard();
  updateSafetyGuardrail();

  // Presets
  container.querySelectorAll(".runner-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = PRESETS.find((x) => x.id === btn.getAttribute("data-preset"));
      if (!p) return;
      scSel.value = p.id;
      if (p.env && envs[p.env]) envSel.value = p.env;
      container.querySelector("#run-level").value = p.level || "";
      container.querySelector("#run-tag").value = p.tag || "";
      updateScenarioCard();
      updateSafetyGuardrail();
      showToast(`Preset cargado: ${p.label}`, "info", 2000);
    });
  });

  // ── Live Chart & Console State ──────────────────────────────────────────
  const livePoints = [];
  const rawLogs = [];
  const consoleEl = container.querySelector("#live-console");
  const filterSel = container.querySelector("#live-log-filter");
  const autoscrollCb = container.querySelector("#live-autoscroll");

  const liveChart = createChart("live-metrics-chart", {
    type: "line",
    data: {
      labels: [],
      datasets: [
        { label: "TPS", data: [], yAxisID: "y", borderColor: PALETTE.blue, tension: 0.2, pointRadius: 1.5 },
        { label: "p95 (ms)", data: [], yAxisID: "y1", borderColor: PALETTE.amber, tension: 0.2, pointRadius: 1 },
        { label: "p99 (ms)", data: [], yAxisID: "y1", borderColor: PALETTE.red, tension: 0.2, pointRadius: 1.5 },
      ],
    },
    options: {
      animation: false,
      scales: {
        x: { ticks: { maxTicksLimit: 8 } },
        y: { type: "linear", position: "left", beginAtZero: true, title: { display: true, text: "TPS" } },
        y1: { type: "linear", position: "right", beginAtZero: true, grid: { drawOnChartArea: false }, title: { display: true, text: "ms" } },
      },
    },
  });

  function renderConsole() {
    const mode = filterSel.value;
    const filtered = mode === "warn"
      ? rawLogs.filter((l) => /error|warn|fail|exception|traceback|429|500/i.test(l))
      : rawLogs;

    consoleEl.textContent = "";
    if (filtered.length === 0) {
      consoleEl.textContent = rawLogs.length === 0 ? "Esperando ejecución..." : "Sin líneas que coincidan con el filtro.";
      return;
    }
    const frag = document.createDocumentFragment();
    for (const line of filtered) {
      const div = document.createElement("div");
      div.textContent = line;
      if (/error|fail|exception|traceback|500/i.test(line)) div.className = "console-line-err";
      else if (/warn|429/i.test(line)) div.className = "console-line-warn";
      frag.appendChild(div);
    }
    consoleEl.appendChild(frag);
    if (autoscrollCb.checked) {
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  }

  filterSel.addEventListener("change", renderConsole);
  container.querySelector("#live-clear-log").addEventListener("click", () => {
    rawLogs.length = 0;
    renderConsole();
  });
  container.querySelector("#live-copy-log").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(rawLogs.join("\n"));
      showToast("Log copiado al portapapeles.", "pass", 2000);
    } catch {
      showToast("No se pudo copiar al portapapeles.", "warn");
    }
  });

  function updateStatusUI(st) {
    const status = String(st.status || "idle").toLowerCase();
    const isRunning = status === "running";
    container.querySelector("#live-status-badge").innerHTML = statusBadgeHtml(status);
    container.querySelector("#live-elapsed").textContent = st.elapsed_s != null ? fmtDuration(st.elapsed_s) : "0s";
    startBtn.disabled = isRunning;
    stopBtn.disabled = !isRunning;

    const finBanner = container.querySelector("#live-finished-banner");
    const finText = container.querySelector("#live-finished-text");
    const finLink = container.querySelector("#live-open-detail-link");

    if ((status === "finished" || status === "failed") && st.run_id) {
      finBanner.className = `banner ${status === "finished" ? "banner-pass" : "banner-warn"}`;
      finText.textContent = `Ejecución finalizada (${status.toUpperCase()}) · Run ID: ${st.run_id}`;
      finLink.href = `#/results/${encodeURIComponent(st.run_id)}`;
      finBanner.classList.remove("hidden");
    } else if (isRunning) {
      finBanner.classList.add("hidden");
    }
  }

  function pushLiveMetrics(m) {
    if (!m || !m.has_data) return;
    container.querySelector("#live-kpi-rps").textContent = `${fmtNum(m.rps, 2)} TPS`;
    container.querySelector("#live-kpi-users").textContent = `Usuarios: ${fmtNum(m.users)}`;
    container.querySelector("#live-kpi-p99").textContent = fmtMs(m.p99_ms);
    container.querySelector("#live-kpi-p95").textContent = `p95: ${fmtMs(m.p95_ms)} · p50: ${fmtMs(m.p50_ms)}`;
    container.querySelector("#live-kpi-reqs").textContent = fmtNum(m.total_requests);
    container.querySelector("#live-kpi-fails").textContent = `Fallos: ${fmtNum(m.total_failures)}`;

    const tsLabel = new Date((m.ts || Date.now() / 1000) * 1000).toTimeString().slice(0, 8);
    livePoints.push({ label: tsLabel, rps: m.rps, p95: m.p95_ms, p99: m.p99_ms });
    if (livePoints.length > 40) livePoints.shift();

    if (liveChart) {
      liveChart.data.labels = livePoints.map((p) => p.label);
      liveChart.data.datasets[0].data = livePoints.map((p) => p.rps);
      liveChart.data.datasets[1].data = livePoints.map((p) => p.p95);
      liveChart.data.datasets[2].data = livePoints.map((p) => p.p99);
      liveChart.update("none");
    }
  }

  // ── SSE Connection ──────────────────────────────────────────────────────
  const es = new EventSource("/api/runs/stream");
  es.addEventListener("snapshot", (ev) => {
    try {
      const snap = JSON.parse(ev.data);
      updateStatusUI(snap);
      rawLogs.length = 0;
      for (const l of snap.logs || []) rawLogs.push(l);
      renderConsole();
    } catch {
      // ignore
    }
  });
  es.addEventListener("logs", (ev) => {
    try {
      const payload = JSON.parse(ev.data);
      for (const l of payload.lines || []) rawLogs.push(l);
      if (rawLogs.length > 2500) rawLogs.splice(0, rawLogs.length - 2500);
      renderConsole();
    } catch {
      // ignore
    }
  });
  es.addEventListener("status", (ev) => {
    try {
      updateStatusUI(JSON.parse(ev.data));
    } catch {
      // ignore
    }
  });
  es.addEventListener("metrics", (ev) => {
    try {
      pushLiveMetrics(JSON.parse(ev.data));
    } catch {
      // ignore
    }
  });

  // ── Form Submit & Stop Handlers ─────────────────────────────────────────
  const numOrNull = (sel) => {
    const v = container.querySelector(sel).value.trim();
    return v === "" ? null : Number(v);
  };

  container.querySelector("#runner-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      scenario: scSel.value,
      env: envSel.value,
      level: container.querySelector("#run-level").value || null,
      level_from: container.querySelector("#run-level-from").value || null,
      level_to: container.querySelector("#run-level-to").value || null,
      tps: numOrNull("#run-tps"),
      users: numOrNull("#run-users"),
      duration: numOrNull("#run-duration"),
      step_duration: numOrNull("#run-step-duration"),
      fraud_ratio: numOrNull("#run-fraud-ratio"),
      tenants: numOrNull("#run-tenants"),
      workers: Number(container.querySelector("#run-workers").value || 1),
      slo_profile: container.querySelector("#run-slo").value || null,
      manage_sut: container.querySelector("#run-manage-sut").checked,
      sut_workers: numOrNull("#run-sut-workers"),
      sut_pool: numOrNull("#run-sut-pool"),
      ml_timeout_ms: numOrNull("#run-ml-timeout"),
      tag: container.querySelector("#run-tag").value.trim(),
      allow_prod: container.querySelector("#run-allow-prod").checked,
      confirm_tenant: container.querySelector("#run-confirm-tenant").value.trim() || null,
      target_url_override: targetOverride.value.trim() || null,
    };
    try {
      livePoints.length = 0;
      rawLogs.length = 0;
      renderConsole();
      await api.startRun(payload);
      showToast(`Prueba ${payload.scenario} iniciada en entorno ${payload.env}.`, "pass");
    } catch (err) {
      showToast(`Error al iniciar prueba: ${err.message}`, "fail");
    }
  });

  stopBtn.addEventListener("click", async () => {
    const ok = await confirmModal({
      title: "Detener prueba en ejecución",
      message: "¿Deseas enviar SIGTERM al proceso activo de Locust/stressctl?",
      confirmLabel: "Detener",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.stopRun();
      showToast("Señal de detención enviada.", "warn");
    } catch (err) {
      showToast(`Error al detener: ${err.message}`, "fail");
    }
  });

  // Cleanup SSE on route change
  return () => {
    es.close();
  };
}
