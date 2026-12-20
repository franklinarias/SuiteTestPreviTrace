/**
 * Run Detail view (#/results/{run_id}):
 * Executive header, 6 KPIs, 5 interactive Chart.js charts, SLO budget table,
 * and secondary tabs (Validators, Infrastructure, Errors/Exceptions, Plan & Artifacts).
 */

import { api } from "../api.js";
import { createChart, PALETTE } from "../charts.js";
import {
  escapeHtml,
  fmtDuration,
  fmtMs,
  fmtNum,
  fmtPct,
  iconSvg,
  statusBadgeHtml,
} from "../ui.js";

function renderSloBar(actual, budget) {
  if (!budget || budget <= 0) return "";
  const pct = Math.min(100, Math.round((actual / budget) * 100));
  const cls = actual > budget ? "fail" : (actual / budget >= 0.85 ? "warn" : "pass");
  return `
    <div class="slo-bar-track" title="${pct}% del presupuesto SLO (${fmtMs(budget)})">
      <div class="slo-bar-fill ${cls}" style="width:${pct}%;"></div>
    </div>
  `;
}

export async function renderRunDetail(container, _state, runId) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando telemetría de <span class="mono">${escapeHtml(runId)}</span>...</div></div>`;

  let detail;
  let ts;
  let failuresData;
  try {
    [detail, ts, failuresData] = await Promise.all([
      api.getResult(runId),
      api.getTimeseries(runId, 240),
      api.getFailures(runId, 200),
    ]);
  } catch (err) {
    container.innerHTML = `<div class="banner banner-fail">No se pudo cargar la corrida ${escapeHtml(runId)}: ${escapeHtml(err.message)}</div>`;
    return;
  }

  const sc = detail.scenario || {};
  const sut = detail.sut || {};
  const agg = detail.aggregate || {};
  const gm = detail.global_metrics || {};
  const channels = detail.channels || [];
  const validators = detail.validators || [];
  const files = detail.files || [];
  const duration = detail.duration_sec || ts.duration_sec || 0;
  const peakRps = ts.peak_rps || agg.rps || 0;

  const detVal = validators.find((v) => v.check === "detection");
  const idemVal = validators.find((v) => v.check === "idempotency");
  const recallStr = detVal && detVal.overall_recall_pct !== undefined
    ? fmtPct(detVal.overall_recall_pct)
    : "—";
  const idemStr = idemVal ? (idemVal.passed ? "PASS" : "FAIL") : "—";

  const showCapacity = (sc.id === "S05" || sc.id === "S06" || sc.shape === "step" || sc.shape === "breakpoint")
    && (ts.capacity_curve || []).length >= 3;

  container.innerHTML = `
    <div class="stack-md">
      <!-- Executive Header -->
      <div class="card">
        <div class="card-body">
          <div class="section-header" style="margin-bottom:0;">
            <div>
              <div class="row-gap">
                ${statusBadgeHtml(detail.overall_status)}
                <h1 class="section-title mono" style="font-size:17px;">${escapeHtml(detail.run_id || runId)}</h1>
                ${detail.tag ? `<span class="badge badge-info">${escapeHtml(detail.tag)}</span>` : ""}
              </div>
              <p class="section-desc" style="margin-top:6px;">
                Escenario <strong class="mono">${escapeHtml(sc.id || "—")}</strong> (${escapeHtml(sc.name || "—")})
                · Mix <span class="mono">${escapeHtml(sc.mix || "—")}</span>
                · Shape <span class="mono">${escapeHtml(sc.shape || "—")}</span>
                · Target <span class="mono">${escapeHtml(sut.target_url || "—")}</span>
                · Duración <span class="mono">${fmtDuration(duration)}</span>
              </p>
            </div>
            <div class="row-gap">
              ${files.includes("report.html") ? `<a class="btn btn-primary btn-sm" href="/api/results/${encodeURIComponent(runId)}/report" target="_blank" rel="noopener">Reporte Imprimible (PDF)</a>` : ""}
              <a class="btn btn-secondary btn-sm" href="/api/results/${encodeURIComponent(runId)}/bundle">${iconSvg("download", 14)} Descargar ZIP</a>
              <a class="btn btn-secondary btn-sm" href="#/compare?baseline=${encodeURIComponent(runId)}">${iconSvg("compare", 14)} Usar como Baseline</a>
            </div>
          </div>
        </div>
      </div>

      <!-- 6 Executive KPIs -->
      <div class="grid-6">
        <div class="kpi-card kpi-info">
          <div class="kpi-label">Requests Totales</div>
          <div class="kpi-value">${fmtNum(agg.requests)}</div>
          <div class="kpi-meta">Duración: ${fmtDuration(duration)}</div>
        </div>
        <div class="kpi-card kpi-pass">
          <div class="kpi-label">TPS Promedio / Pico</div>
          <div class="kpi-value">${fmtNum(agg.rps, 2)}</div>
          <div class="kpi-meta">Pico: ${fmtNum(peakRps, 2)} TPS · Meta: ${fmtNum(sc.target_tps, 1)}</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Latencia Global p99</div>
          <div class="kpi-value">${fmtMs(agg.p99_ms)}</div>
          <div class="kpi-meta">p50 ${fmtMs(agg.p50_ms)} · p95 ${fmtMs(agg.p95_ms)}</div>
        </div>
        <div class="kpi-card ${(gm.http_5xx_count || 0) > 0 ? "kpi-fail" : ((agg.failures || 0) > 0 ? "kpi-warn" : "kpi-pass")}">
          <div class="kpi-label">Errores (Tot / 5xx / 429)</div>
          <div class="kpi-value">${fmtNum(agg.failures || 0)}</div>
          <div class="kpi-meta">5xx: ${fmtNum(gm.http_5xx_count || 0)} · 429: ${fmtNum(gm.http_429_count || 0)}</div>
        </div>
        <div class="kpi-card ${(gm.degraded_ratio || 0) > 0.01 ? "kpi-warn" : "kpi-pass"}">
          <div class="kpi-label">Modo Degradado</div>
          <div class="kpi-value">${fmtPct((gm.degraded_ratio || 0) * 100, 2)}</div>
          <div class="kpi-meta">${fmtNum(gm.degraded_count || 0)} respuestas degradadas</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Detección / Idempotencia</div>
          <div class="kpi-value">${recallStr}</div>
          <div class="kpi-meta">Idempotencia: ${idemStr}</div>
        </div>
      </div>

      <!-- Charts Row 1: Throughput+Users & Latency Percentiles Over Time -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">1. Curva de Throughput y Usuarios</h2>
              <div class="card-subtitle">Requests/s y usuarios concurrentes (locust_stats_history.csv)</div>
            </div>
          </div>
          <div class="card-body">
            ${(ts.history || []).length === 0
              ? `<div class="empty-state">No hay serie histórica de Locust para esta corrida.</div>`
              : `<div class="chart-box"><canvas id="rd-chart-tps"></canvas></div>`}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">2. Evolución de Percentiles de Latencia</h2>
              <div class="card-subtitle">Cliente (p50/p95/p99) vs Motor PreviTrace (server_p95/server_p99)</div>
            </div>
          </div>
          <div class="card-body">
            ${(ts.server_latency || []).length === 0 && (ts.history || []).length === 0
              ? `<div class="empty-state">No hay métricas de latencia temporal disponibles.</div>`
              : `<div class="chart-box"><canvas id="rd-chart-latency"></canvas></div>`}
          </div>
        </div>
      </div>

      <!-- Charts Row 2: Client vs Server per Channel & Action Distribution -->
      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">3. Cliente vs Motor por Canal (p99 vs SLO)</h2>
              <div class="card-subtitle">Evidencia la brecha entre red/proxy y el motor de riesgo</div>
            </div>
          </div>
          <div class="card-body">
            ${channels.length === 0
              ? `<div class="empty-state">Sin canales registrados.</div>`
              : `<div class="chart-box"><canvas id="rd-chart-channels"></canvas></div>`}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">4. Distribución de Decisiones de Fraude</h2>
              <div class="card-subtitle">Acciones emitidas por el motor (APPROVE, REVIEW, BLOCK, etc.)</div>
            </div>
          </div>
          <div class="card-body">
            ${Object.keys(gm.action_distribution || {}).length === 0
              ? `<div class="empty-state">Sin distribución de acciones registrada.</div>`
              : `<div class="chart-box"><canvas id="rd-chart-actions"></canvas></div>`}
          </div>
        </div>
      </div>

      <!-- Optional Chart 5: Capacity Curve (S05/S06) -->
      ${showCapacity ? `
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">5. Curva de Capacidad (TPS vs Percentiles de Latencia)</h2>
              <div class="card-subtitle">Relación carga-latencia para identificar punto de saturación / ruptura</div>
            </div>
          </div>
          <div class="card-body">
            <div class="chart-box"><canvas id="rd-chart-capacity"></canvas></div>
          </div>
        </div>
      ` : ""}

      <!-- SLO Table by Channel -->
      <div class="card">
        <div class="card-header">
          <h2 class="card-title">Cumplimiento de SLOs por Canal</h2>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>Canal</th>
                <th class="num-col">Reqs</th>
                <th class="num-col">TPS</th>
                <th class="num-col">p50</th>
                <th class="num-col">p95 (SLO)</th>
                <th class="num-col">p99 (SLO)</th>
                <th class="num-col">Motor p99</th>
                <th class="num-col">Err %</th>
                <th>SLO</th>
              </tr>
            </thead>
            <tbody>
              ${channels.map((c) => `
                <tr>
                  <td class="mono" style="font-weight:600;">${escapeHtml(c.channel)}</td>
                  <td class="num-col">${fmtNum(c.requests)}</td>
                  <td class="num-col">${fmtNum(c.rps, 2)}</td>
                  <td class="num-col">${fmtMs(c.p50_ms)}</td>
                  <td class="num-col">
                    ${fmtMs(c.p95_ms)} ${c.slo_p95_ms ? `<span style="color:var(--text-muted);">/ ${fmtNum(c.slo_p95_ms, 0)}</span>` : ""}
                    ${renderSloBar(c.p95_ms, c.slo_p95_ms)}
                  </td>
                  <td class="num-col">
                    <strong>${fmtMs(c.p99_ms)}</strong> ${c.slo_p99_ms ? `<span style="color:var(--text-muted);">/ ${fmtNum(c.slo_p99_ms, 0)}</span>` : ""}
                    ${renderSloBar(c.p99_ms, c.slo_p99_ms)}
                  </td>
                  <td class="num-col">${c.server_p99_ms > 0 ? fmtMs(c.server_p99_ms) : "—"}</td>
                  <td class="num-col">${fmtPct((c.error_rate || 0) * 100, 2)}</td>
                  <td>${statusBadgeHtml(c.passed ? "PASS" : "FAIL")}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>

      <!-- Secondary Observability Tabs -->
      <div class="card">
        <div class="card-body">
          <div class="tabs-bar" style="margin-top:-6px;">
            <button class="tab-btn active" data-rd-tab="validators" type="button">Validadores (${validators.length})</button>
            <button class="tab-btn" data-rd-tab="infra" type="button">Infraestructura</button>
            <button class="tab-btn" data-rd-tab="failures" type="button">Errores y Excepciones (${failuresData.total_failures_types + failuresData.total_exceptions_types})</button>
            <button class="tab-btn" data-rd-tab="artifacts" type="button">Plan y Artefactos (${files.length})</button>
          </div>
          <div id="rd-tab-panel"></div>
        </div>
      </div>
    </div>
  `;

  // ── Render Charts ────────────────────────────────────────────────────────
  const history = ts.history || [];
  if (history.length > 0) {
    createChart("rd-chart-tps", {
      type: "line",
      data: {
        labels: history.map((p) => `${p.elapsed_s}s`),
        datasets: [
          {
            label: "TPS (Requests/s)",
            data: history.map((p) => p.rps),
            yAxisID: "y",
            borderColor: PALETTE.blue,
            backgroundColor: "rgba(2, 132, 199, 0.14)",
            fill: true,
            pointRadius: 0,
            tension: 0.2,
          },
          {
            label: "Usuarios activos",
            data: history.map((p) => p.users),
            yAxisID: "y1",
            borderColor: PALETTE.slate,
            borderDash: [4, 4],
            pointRadius: 0,
            tension: 0.1,
          },
        ],
      },
      options: {
        scales: {
          x: { ticks: { maxTicksLimit: 10 } },
          y: { type: "linear", position: "left", beginAtZero: true, title: { display: true, text: "TPS" } },
          y1: { type: "linear", position: "right", beginAtZero: true, grid: { drawOnChartArea: false }, title: { display: true, text: "Usuarios" } },
        },
      },
    });
  }

  const srvLat = ts.server_latency || [];
  if (srvLat.length > 0) {
    createChart("rd-chart-latency", {
      type: "line",
      data: {
        labels: srvLat.map((p) => `${p.elapsed_s}s`),
        datasets: [
          { label: "Cliente p99", data: srvLat.map((p) => p.client_p99_ms), borderColor: PALETTE.red, pointRadius: 0, tension: 0.2 },
          { label: "Cliente p95", data: srvLat.map((p) => p.client_p95_ms), borderColor: PALETTE.amber, pointRadius: 0, tension: 0.2 },
          { label: "Cliente p50", data: srvLat.map((p) => p.client_p50_ms), borderColor: PALETTE.blue, pointRadius: 0, tension: 0.2 },
          { label: "Motor p99", data: srvLat.map((p) => p.server_p99_ms), borderColor: PALETTE.emerald, borderDash: [4, 3], pointRadius: 0, tension: 0.2 },
          { label: "Motor p95", data: srvLat.map((p) => p.server_p95_ms), borderColor: PALETTE.indigo, borderDash: [2, 2], pointRadius: 0, tension: 0.2 },
        ],
      },
      options: {
        scales: {
          x: { ticks: { maxTicksLimit: 10 } },
          y: { beginAtZero: true, title: { display: true, text: "ms" } },
        },
      },
    });
  } else if (history.length > 0) {
    createChart("rd-chart-latency", {
      type: "line",
      data: {
        labels: history.map((p) => `${p.elapsed_s}s`),
        datasets: [
          { label: "Cliente p99", data: history.map((p) => p.p99_ms), borderColor: PALETTE.red, pointRadius: 0, tension: 0.2 },
          { label: "Cliente p95", data: history.map((p) => p.p95_ms), borderColor: PALETTE.amber, pointRadius: 0, tension: 0.2 },
          { label: "Cliente p50", data: history.map((p) => p.p50_ms), borderColor: PALETTE.blue, pointRadius: 0, tension: 0.2 },
        ],
      },
      options: {
        scales: {
          x: { ticks: { maxTicksLimit: 10 } },
          y: { beginAtZero: true, title: { display: true, text: "ms" } },
        },
      },
    });
  }

  if (channels.length > 0) {
    createChart("rd-chart-channels", {
      type: "bar",
      data: {
        labels: channels.map((c) => c.channel),
        datasets: [
          { label: "Cliente p99 (ms)", data: channels.map((c) => c.p99_ms), backgroundColor: PALETTE.navy },
          { label: "Motor p99 (ms)", data: channels.map((c) => c.server_p99_ms), backgroundColor: PALETTE.emerald },
          { label: "SLO p99 (ms)", data: channels.map((c) => c.slo_p99_ms || 0), backgroundColor: "rgba(217, 119, 6, 0.35)", borderColor: PALETTE.amber, borderWidth: 1 },
        ],
      },
      options: {
        scales: {
          x: { ticks: { maxRotation: 30, minRotation: 0 } },
          y: { beginAtZero: true, title: { display: true, text: "ms" } },
        },
      },
    });
  }

  const actions = gm.action_distribution || {};
  const actionKeys = Object.keys(actions);
  if (actionKeys.length > 0) {
    const colorMap = {
      APPROVE: PALETTE.emerald,
      OK: PALETTE.blue,
      MATCH: PALETTE.sky,
      REVIEW: PALETTE.amber,
      CHALLENGE: PALETTE.indigo,
      MISMATCH: "#EA580C",
      BLOCK: PALETTE.red,
    };
    createChart("rd-chart-actions", {
      type: "doughnut",
      data: {
        labels: actionKeys,
        datasets: [
          {
            data: actionKeys.map((k) => actions[k]),
            backgroundColor: actionKeys.map((k) => colorMap[k] || PALETTE.slate),
            borderWidth: 1,
          },
        ],
      },
      options: { cutout: "58%" },
    });
  }

  if (showCapacity) {
    const cap = ts.capacity_curve || [];
    createChart("rd-chart-capacity", {
      type: "line",
      data: {
        labels: cap.map((p) => `${fmtNum(p.rps, 1)} TPS`),
        datasets: [
          { label: "p99 (ms)", data: cap.map((p) => p.p99_ms), borderColor: PALETTE.red, pointRadius: 2, tension: 0.2 },
          { label: "p95 (ms)", data: cap.map((p) => p.p95_ms), borderColor: PALETTE.amber, pointRadius: 2, tension: 0.2 },
          { label: "p50 (ms)", data: cap.map((p) => p.p50_ms), borderColor: PALETTE.blue, pointRadius: 2, tension: 0.2 },
        ],
      },
      options: {
        scales: {
          x: { title: { display: true, text: "Throughput (TPS)" } },
          y: { beginAtZero: true, title: { display: true, text: "Latencia (ms)" } },
        },
      },
    });
  }

  // ── Secondary Tabs ───────────────────────────────────────────────────────
  const tabPanel = container.querySelector("#rd-tab-panel");
  let planCache = null;

  async function renderSecondaryTab(tabName) {
    if (tabName === "validators") {
      if (validators.length === 0) {
        tabPanel.innerHTML = `<div class="empty-state">No se ejecutaron validadores en esta corrida.</div>`;
        return;
      }
      tabPanel.innerHTML = `
        <div class="stack-md">
          ${validators.map((v) => {
            const byPat = v.by_pattern && typeof v.by_pattern === "object" ? Object.entries(v.by_pattern) : [];
            return `
              <div class="card">
                <div class="card-header">
                  <span class="card-title mono">${escapeHtml(v.check || "validator")}</span>
                  ${statusBadgeHtml(v.passed ? "PASS" : "FAIL")}
                </div>
                <div class="card-body">
                  ${byPat.length > 0 ? `
                    <div class="table-wrap" style="margin-bottom:10px;">
                      <table class="data-table">
                        <thead><tr><th>Patrón de Fraude</th><th class="num-col">Total</th><th class="num-col">Detectados</th><th class="num-col">Recall</th></tr></thead>
                        <tbody>
                          ${byPat.map(([pName, stats]) => `
                            <tr>
                              <td class="mono">${escapeHtml(pName)}</td>
                              <td class="num-col">${fmtNum(stats.total)}</td>
                              <td class="num-col">${fmtNum(stats.detected)}</td>
                              <td class="num-col">${fmtPct(stats.recall_pct)}</td>
                            </tr>
                          `).join("")}
                        </tbody>
                      </table>
                    </div>
                  ` : ""}
                  <pre class="mono" style="margin:0;font-size:12px;color:var(--text-secondary);white-space:pre-wrap;">${escapeHtml(JSON.stringify(v, null, 2))}</pre>
                </div>
              </div>
            `;
          }).join("")}
        </div>
      `;
    } else if (tabName === "infra") {
      const pg = detail.postgres_peaks || {};
      const pgmq = detail.pgmq_peaks || {};
      const e2e = detail.e2e_probe || {};
      const chaos = detail.chaos_events || [];

      tabPanel.innerHTML = `
        <div class="grid-3">
          <div class="card">
            <div class="card-header"><h3 class="card-title">PostgreSQL (Picos)</h3></div>
            <div class="card-body">
              <div class="stack-md" style="gap:6px;font-size:13px;">
                <div>Conexiones activas máx: <strong class="mono">${fmtNum(pg.max_active_conns || 0)}</strong></div>
                <div>Conexiones totales máx: <strong class="mono">${fmtNum(pg.max_total_conns || 0)}</strong></div>
                <div>Esperando lock máx: <strong class="mono">${fmtNum(pg.max_waiting_conns || 0)}</strong></div>
                <div>Tabla events: <strong class="mono">${fmtNum(pg.final_events_mb || 0, 2)} MB</strong></div>
                <div>Tabla decisions: <strong class="mono">${fmtNum(pg.final_decisions_mb || 0, 2)} MB</strong></div>
              </div>
            </div>
          </div>
          <div class="card">
            <div class="card-header"><h3 class="card-title">Colas PGMQ</h3></div>
            <div class="card-body">
              ${Object.keys(pgmq).length === 0
                ? `<div style="color:var(--text-muted);font-size:13px;">Sin métricas PGMQ recolectadas (modo remoto o sin monitor Postgres).</div>`
                : Object.entries(pgmq).map(([q, st]) => `
                    <div style="margin-bottom:8px;font-size:13px;">
                      <div class="mono" style="font-weight:600;">${escapeHtml(q)}</div>
                      <div style="color:var(--text-secondary);">Max depth: ${fmtNum(st.max_queue_length)} · Max age: ${fmtNum(st.max_oldest_age_sec)}s</div>
                    </div>
                  `).join("")}
            </div>
          </div>
          <div class="card">
            <div class="card-header"><h3 class="card-title">Sonda E2E y Caos</h3></div>
            <div class="card-body" style="font-size:13px;">
              <div>Sondas enviadas: <strong class="mono">${fmtNum(e2e.probes_sent || 0)}</strong></div>
              <div>Alertas observadas: <strong class="mono">${fmtNum(e2e.alerts_observed || 0)}</strong></div>
              <div>Latencia E2E p99: <strong class="mono">${e2e.p99_ms ? fmtMs(e2e.p99_ms) : "—"}</strong></div>
              <div style="margin-top:8px;">Eventos de caos: <strong class="mono">${fmtNum(chaos.length)}</strong></div>
            </div>
          </div>
        </div>
      `;
    } else if (tabName === "failures") {
      const fList = failuresData.failures || [];
      const eList = failuresData.exceptions || [];
      if (fList.length === 0 && eList.length === 0) {
        tabPanel.innerHTML = `<div class="empty-state"><div class="empty-state-title">Sin errores ni excepciones</div><div>La ejecución cerró con 0 fallos HTTP y 0 excepciones en Locust.</div></div>`;
        return;
      }
      tabPanel.innerHTML = `
        <div class="stack-md">
          ${fList.length > 0 ? `
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Método</th><th>Canal</th><th>Error</th><th class="num-col">Ocurrencias</th></tr></thead>
                <tbody>
                  ${fList.map((f) => `
                    <tr>
                      <td class="mono">${escapeHtml(f.method)}</td>
                      <td class="mono">${escapeHtml(f.name)}</td>
                      <td class="mono" style="font-size:12px;color:var(--status-fail);">${escapeHtml(f.error)}</td>
                      <td class="num-col">${fmtNum(f.occurrences)}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          ` : ""}
          ${eList.length > 0 ? `
            <div class="stack-md">
              ${eList.map((ex) => `
                <div class="banner banner-fail">
                  <div>
                    <div class="mono" style="font-weight:700;">[${fmtNum(ex.count)}x] ${escapeHtml(ex.message)}</div>
                    <pre class="mono" style="margin:6px 0 0;font-size:11px;white-space:pre-wrap;">${escapeHtml(ex.traceback)}</pre>
                  </div>
                </div>
              `).join("")}
            </div>
          ` : ""}
        </div>
      `;
    } else if (tabName === "artifacts") {
      if (planCache === null && files.includes("plan.json")) {
        try {
          const resp = await fetch(`/api/results/${encodeURIComponent(runId)}/artifacts/plan.json`, { credentials: "same-origin" });
          planCache = resp.ok ? await resp.text() : "No disponible";
        } catch {
          planCache = "No disponible";
        }
      }
      tabPanel.innerHTML = `
        <div class="stack-md">
          <div class="row-gap">
            ${files.map((f) => `
              <a class="btn btn-secondary btn-sm mono" href="/api/results/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(f)}" download>
                ${iconSvg("download", 13)} ${escapeHtml(f)}
              </a>
            `).join("")}
          </div>
          ${planCache ? `
            <div>
              <div class="form-label" style="margin-bottom:6px;">plan.json</div>
              <pre class="console-box" style="height:260px;">${escapeHtml(planCache)}</pre>
            </div>
          ` : ""}
        </div>
      `;
    }
  }

  container.querySelectorAll("[data-rd-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const t = btn.getAttribute("data-rd-tab");
      container.querySelectorAll("[data-rd-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      renderSecondaryTab(t);
    });
  });

  renderSecondaryTab("validators");
}
