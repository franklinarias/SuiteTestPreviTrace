/**
 * Executive Overview view (#/overview):
 * 6 KPI cards, historical TPS & p95/p99 trend chart, recent runs table, and quick actions.
 */

import { api } from "../api.js";
import { createChart, PALETTE } from "../charts.js";
import { escapeHtml, fmtMs, fmtNum, fmtPct, iconSvg, statusBadgeHtml } from "../ui.js";

export async function renderOverview(container) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando resumen ejecutivo...</div></div>`;
  try {
    const data = await api.getOverview(15);
    const k = data.kpis || {};
    const best = k.best_tps;
    const latest = k.latest;
    const recent = data.recent_runs || [];
    const trend = data.trend || [];

    const compareLatestHref = recent.length >= 2
      ? `#/compare?baseline=${encodeURIComponent(recent[1].run_id)}&candidate=${encodeURIComponent(recent[0].run_id)}`
      : "#/compare";

    container.innerHTML = `
      <div class="stack-md">
        <div class="section-header">
          <div>
            <h1 class="section-title">Resumen Ejecutivo</h1>
            <p class="section-desc">Indicadores consolidados de capacidad, latencia SLO y detección de fraude.</p>
          </div>
          <div class="row-gap">
            <a class="btn btn-primary" href="#/runner?preset=S01">${iconSvg("play", 14)} Smoke Test (S01)</a>
            <a class="btn btn-secondary" href="#/runner?preset=S18">Validación Demo (S18)</a>
            <a class="btn btn-secondary" href="${compareLatestHref}">${iconSvg("compare", 14)} Comparar últimas 2</a>
          </div>
        </div>

        <div class="grid-6">
          <div class="kpi-card kpi-info">
            <div class="kpi-label">Corridas / Éxito</div>
            <div class="kpi-value">${fmtNum(k.total_runs)}</div>
            <div class="kpi-meta">${fmtPct(k.pass_rate_pct)} PASS (${fmtNum(k.passed_runs)} / ${fmtNum(k.total_runs)})</div>
          </div>

          <div class="kpi-card kpi-pass">
            <div class="kpi-label">Mejor TPS Observado</div>
            <div class="kpi-value">${best ? `${fmtNum(best.rps, 2)} TPS` : "—"}</div>
            <div class="kpi-meta mono">${best ? `${fmtMs(best.p99_ms)} p99 · ${escapeHtml(best.scenario_id || best.run_id)}` : "Sin corridas"}</div>
          </div>

          <div class="kpi-card">
            <div class="kpi-label">Última Latencia p50 / p95 / p99</div>
            <div class="kpi-value">${latest ? fmtMs(latest.p99_ms) : "—"}</div>
            <div class="kpi-meta">${latest ? `p50 ${fmtMs(latest.p50_ms)} · p95 ${fmtMs(latest.p95_ms)} · Motor ${fmtMs(latest.server_p99_ms)}` : "Sin datos"}</div>
          </div>

          <div class="kpi-card">
            <div class="kpi-label">Recall / FPR Detección</div>
            <div class="kpi-value">${k.latest_fraud_recall_pct !== null && k.latest_fraud_recall_pct !== undefined ? fmtPct(k.latest_fraud_recall_pct) : "—"}</div>
            <div class="kpi-meta">${k.latest_fraud_fpr_pct !== null && k.latest_fraud_fpr_pct !== undefined ? `FPR: ${fmtPct(k.latest_fraud_fpr_pct, 2)} · Controles negativos` : "Validador de detección más reciente"}</div>
          </div>

          <div class="kpi-card ${(k.recent_http_5xx || 0) > 0 ? "kpi-fail" : ((k.recent_http_429 || 0) > 0 ? "kpi-warn" : "kpi-pass")}">
            <div class="kpi-label">Errores 5xx / 429</div>
            <div class="kpi-value">${fmtNum(k.recent_http_5xx)} / ${fmtNum(k.recent_http_429)}</div>
            <div class="kpi-meta">Acumulado últimas ${fmtNum(k.window_size)} corridas</div>
          </div>

          <div class="kpi-card ${k.latest_idempotency_passed === false ? "kpi-fail" : "kpi-pass"}">
            <div class="kpi-label">Veredicto Idempotencia</div>
            <div class="kpi-value">${k.latest_idempotency_passed === null || k.latest_idempotency_passed === undefined ? "—" : (k.latest_idempotency_passed ? "PASS" : "FAIL")}</div>
            <div class="kpi-meta">Control anti-duplicados</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Tendencia Histórica (TPS vs Latencia p95 / p99)</h2>
              <div class="card-subtitle">Últimas ${fmtNum(trend.length)} corridas · Puntos verdes indican PASS, rojos indican FAIL</div>
            </div>
          </div>
          <div class="card-body">
            ${trend.length === 0
              ? `<div class="empty-state"><div class="empty-state-title">Sin historial de corridas</div><div>Ejecuta un escenario para comenzar a graficar tendencias.</div></div>`
              : `<div class="chart-box"><canvas id="overview-trend-chart"></canvas></div>`}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Actividad Reciente</h2>
            <a class="btn btn-ghost btn-sm" href="#/results">Ver explorador completo</a>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Run ID / Tag</th>
                  <th>Escenario</th>
                  <th>Target SUT</th>
                  <th class="num-col">Reqs</th>
                  <th class="num-col">TPS</th>
                  <th class="num-col">p99</th>
                  <th>Estado</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                ${recent.length === 0
                  ? `<tr><td colspan="8" class="empty-state">No hay corridas registradas todavía.</td></tr>`
                  : recent.map((r) => `
                    <tr>
                      <td>
                        <div class="mono" style="font-weight:600;">${escapeHtml(r.run_id)}</div>
                        ${r.tag ? `<div style="font-size:11px;color:var(--text-muted);">${escapeHtml(r.tag)}</div>` : ""}
                      </td>
                      <td>
                        <span class="badge badge-neutral mono">${escapeHtml((r.scenario && r.scenario.id) || "—")}</span>
                        <span style="margin-left:6px;font-size:12px;color:var(--text-secondary);">${escapeHtml((r.scenario && r.scenario.shape) || "")}</span>
                      </td>
                      <td class="mono" style="font-size:12px;color:var(--text-secondary);">${escapeHtml((r.sut && r.sut.target_url) || "—")}</td>
                      <td class="num-col">${fmtNum(r.aggregate && r.aggregate.requests)}</td>
                      <td class="num-col">${fmtNum(r.aggregate && r.aggregate.rps, 2)}</td>
                      <td class="num-col">${fmtMs(r.aggregate && r.aggregate.p99_ms)}</td>
                      <td>${statusBadgeHtml(r.overall_status)}</td>
                      <td style="text-align:right;">
                        <a class="btn btn-secondary btn-sm" href="#/results/${encodeURIComponent(r.run_id)}">Ver detalle</a>
                      </td>
                    </tr>`).join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    if (trend.length > 0) {
      const labels = trend.map((t) => {
        const shortId = String(t.run_id || "").slice(-11);
        return t.tag ? `${t.scenario_id} (${t.tag})` : `${t.scenario_id} · ${shortId}`;
      });
      const pointColors = trend.map((t) => (t.overall_passed ? PALETTE.emerald : PALETTE.red));

      createChart("overview-trend-chart", {
        type: "line",
        data: {
          labels,
          datasets: [
            {
              label: "TPS promedio",
              data: trend.map((t) => t.rps),
              yAxisID: "y",
              borderColor: PALETTE.blue,
              backgroundColor: "rgba(2, 132, 199, 0.12)",
              pointBackgroundColor: pointColors,
              pointBorderColor: pointColors,
              pointRadius: 4,
              tension: 0.25,
              fill: true,
            },
            {
              label: "p95 (ms)",
              data: trend.map((t) => t.p95_ms),
              yAxisID: "y1",
              borderColor: PALETTE.amber,
              borderDash: [4, 4],
              pointRadius: 2.5,
              tension: 0.25,
            },
            {
              label: "p99 (ms)",
              data: trend.map((t) => t.p99_ms),
              yAxisID: "y1",
              borderColor: PALETTE.navy,
              pointBackgroundColor: pointColors,
              pointRadius: 3.5,
              tension: 0.25,
            },
          ],
        },
        options: {
          scales: {
            x: { ticks: { maxRotation: 25, minRotation: 0 } },
            y: {
              type: "linear",
              position: "left",
              beginAtZero: true,
              title: { display: true, text: "TPS" },
            },
            y1: {
              type: "linear",
              position: "right",
              beginAtZero: true,
              grid: { drawOnChartArea: false },
              title: { display: true, text: "Latencia (ms)" },
            },
          },
        },
      });
    }
  } catch (err) {
    container.innerHTML = `<div class="banner banner-fail">Error al cargar resumen ejecutivo: ${escapeHtml(err.message)}</div>`;
  }
}
