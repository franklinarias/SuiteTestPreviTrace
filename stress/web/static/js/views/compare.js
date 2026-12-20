/**
 * Executive Comparator A vs B view (#/compare):
 * Baseline/Candidate selectors with Swap, Automatic Verdict banner, Delta KPIs,
 * Grouped channel comparison chart (p99 / server_p99 / TPS), channel & validator diffs, JSON export.
 */

import { api } from "../api.js";
import { createChart, PALETTE } from "../charts.js";
import { escapeHtml, fmtMs, fmtNum, fmtPct, iconSvg, showToast, statusBadgeHtml } from "../ui.js";

function fmtSigned(val, decimals = 1, unit = "") {
  const n = Number(val || 0);
  const sign = n > 0 ? "+" : "";
  return `${sign}${fmtNum(n, decimals)}${unit}`;
}

export async function renderCompare(container, _state, params) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando corridas disponibles...</div></div>`;

  let runs = [];
  try {
    runs = await api.listResults();
  } catch (err) {
    container.innerHTML = `<div class="banner banner-fail">Error al cargar corridas: ${escapeHtml(err.message)}</div>`;
    return;
  }

  if (runs.length < 2) {
    container.innerHTML = `
      <div class="card">
        <div class="empty-state">
          <div class="empty-state-title">Se requieren al menos 2 corridas para comparar</div>
          <div>Actualmente hay ${runs.length} corrida(s) registrada(s).</div>
        </div>
      </div>
    `;
    return;
  }

  let baseId = params.get("baseline") || runs[1].run_id;
  let candId = params.get("candidate") || runs[0].run_id;
  if (!runs.some((r) => r.run_id === baseId)) baseId = runs[1].run_id;
  if (!runs.some((r) => r.run_id === candId)) candId = runs[0].run_id;

  let currentDiff = null;
  let chartMetric = "p99";

  const optHtml = (selectedId) => runs.map((r) => {
    const label = `${r.run_id}${r.tag ? ` [${r.tag}]` : ""} · ${(r.scenario && r.scenario.id) || ""} (${r.overall_status})`;
    return `<option value="${escapeHtml(r.run_id)}" ${r.run_id === selectedId ? "selected" : ""}>${escapeHtml(label)}</option>`;
  }).join("");

  container.innerHTML = `
    <div class="stack-md">
      <div class="section-header">
        <div>
          <h1 class="section-title">Comparador Ejecutivo (A vs B)</h1>
          <p class="section-desc">Análisis de regresión de latencia, throughput, errores y validadores entre dos corridas.</p>
        </div>
        <button id="cmp-export-btn" class="btn btn-secondary btn-sm" type="button" disabled>
          ${iconSvg("download", 14)} Exportar JSON
        </button>
      </div>

      <div class="card">
        <div class="card-body">
          <div class="row-gap" style="align-items:flex-end;">
            <div class="form-field" style="flex:1;min-width:260px;">
              <label class="form-label" for="cmp-base">Baseline (A)</label>
              <select id="cmp-base" class="form-select mono">${optHtml(baseId)}</select>
            </div>
            <button id="cmp-swap-btn" class="btn btn-secondary" type="button" title="Invertir Baseline y Candidate">
              ${iconSvg("compare", 14)} A ↔ B
            </button>
            <div class="form-field" style="flex:1;min-width:260px;">
              <label class="form-label" for="cmp-cand">Candidate (B)</label>
              <select id="cmp-cand" class="form-select mono">${optHtml(candId)}</select>
            </div>
            <button id="cmp-run-btn" class="btn btn-primary" type="button">Comparar</button>
          </div>
        </div>
      </div>

      <div id="cmp-output" class="stack-md"></div>
    </div>
  `;

  const baseSel = container.querySelector("#cmp-base");
  const candSel = container.querySelector("#cmp-cand");
  const swapBtn = container.querySelector("#cmp-swap-btn");
  const runBtn = container.querySelector("#cmp-run-btn");
  const exportBtn = container.querySelector("#cmp-export-btn");
  const outputEl = container.querySelector("#cmp-output");

  function renderChannelChart(diff) {
    const chs = diff.channels || [];
    if (chs.length === 0) return;

    let baseSeries;
    let candSeries;
    let yLabel;
    if (chartMetric === "server_p99") {
      baseSeries = chs.map((c) => c.base_server_p99_ms);
      candSeries = chs.map((c) => c.cand_server_p99_ms);
      yLabel = "Motor p99 (ms)";
    } else if (chartMetric === "rps") {
      baseSeries = chs.map((c) => c.base_rps);
      candSeries = chs.map((c) => c.cand_rps);
      yLabel = "Throughput (TPS)";
    } else {
      baseSeries = chs.map((c) => c.base_p99_ms);
      candSeries = chs.map((c) => c.cand_p99_ms);
      yLabel = "Cliente p99 (ms)";
    }

    createChart("cmp-channel-chart", {
      type: "bar",
      data: {
        labels: chs.map((c) => c.channel),
        datasets: [
          { label: `Baseline (${diff.baseline_run})`, data: baseSeries, backgroundColor: PALETTE.slate },
          { label: `Candidate (${diff.candidate_run})`, data: candSeries, backgroundColor: PALETTE.blue },
        ],
      },
      options: {
        scales: {
          x: { ticks: { maxRotation: 30, minRotation: 0 } },
          y: { beginAtZero: true, title: { display: true, text: yLabel } },
        },
      },
    });
  }

  async function executeCompare() {
    outputEl.innerHTML = `<div class="card"><div class="card-body">Calculando deltas...</div></div>`;
    try {
      const diff = await api.compareRuns(baseSel.value, candSel.value);
      currentDiff = diff;
      exportBtn.disabled = false;

      const agg = diff.aggregate_diff || {};
      const verdict = diff.verdict || "NEUTRAL";
      const bannerCls = verdict === "IMPROVED" ? "banner-pass" : (verdict === "REGRESSED" ? "banner-fail" : "banner-info");
      const verdictLabel = verdict === "IMPROVED"
        ? "MEJORA DETECTADA (IMPROVED)"
        : (verdict === "REGRESSED" ? "REGRESIÓN DETECTADA (REGRESSED)" : "RESULTADO NEUTRO (NEUTRAL)");

      outputEl.innerHTML = `
        <div class="banner ${bannerCls}">
          <div style="flex:1;">
            <div class="row-gap" style="margin-bottom:4px;">
              <strong>${verdictLabel}</strong>
              ${statusBadgeHtml(diff.baseline_status)}
              <span>→</span>
              ${statusBadgeHtml(diff.candidate_status)}
            </div>
            <ul style="margin:4px 0 0 18px;padding:0;font-size:13px;">
              ${(diff.verdict_reasons || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("")}
            </ul>
          </div>
        </div>

        <div class="grid-6">
          <div class="kpi-card">
            <div class="kpi-label">TPS Global</div>
            <div class="kpi-value">${fmtNum(agg.cand_rps, 2)}</div>
            <div class="kpi-meta">${fmtSigned(agg.delta_rps, 2, " TPS")} (${fmtSigned(agg.delta_rps_pct, 1, "%")})</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">p50 Global</div>
            <div class="kpi-value">${fmtMs(agg.cand_p50_ms)}</div>
            <div class="kpi-meta">${fmtSigned(agg.delta_p50_ms, 1, " ms")} (${fmtSigned(agg.delta_p50_pct, 1, "%")})</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">p95 Global</div>
            <div class="kpi-value">${fmtMs(agg.cand_p95_ms)}</div>
            <div class="kpi-meta">${fmtSigned(agg.delta_p95_ms, 1, " ms")} (${fmtSigned(agg.delta_p95_pct, 1, "%")})</div>
          </div>
          <div class="kpi-card ${(agg.delta_p99_pct || 0) > 10 ? "kpi-fail" : ((agg.delta_p99_pct || 0) < -10 ? "kpi-pass" : "")}">
            <div class="kpi-label">p99 Cliente</div>
            <div class="kpi-value">${fmtMs(agg.cand_p99_ms)}</div>
            <div class="kpi-meta">${fmtSigned(agg.delta_p99_ms, 1, " ms")} (${fmtSigned(agg.delta_p99_pct, 1, "%")})</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">p99 Motor</div>
            <div class="kpi-value">${fmtMs(agg.cand_server_p99_ms)}</div>
            <div class="kpi-meta">${fmtSigned(agg.delta_server_p99_ms, 1, " ms")}</div>
          </div>
          <div class="kpi-card ${(agg.delta_http_5xx || 0) > 0 ? "kpi-fail" : "kpi-pass"}">
            <div class="kpi-label">Errores 5xx / 429</div>
            <div class="kpi-value">${fmtNum(agg.cand_http_5xx)} / ${fmtNum(agg.cand_http_429)}</div>
            <div class="kpi-meta">Δ 5xx: ${fmtSigned(agg.delta_http_5xx, 0)} · Δ 429: ${fmtSigned(agg.delta_http_429, 0)}</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h2 class="card-title">Comparativa por Canal</h2>
            <div class="row-gap">
              <button class="btn btn-sm ${chartMetric === "p99" ? "btn-primary" : "btn-secondary"}" data-cmp-metric="p99" type="button">p99 Cliente</button>
              <button class="btn btn-sm ${chartMetric === "server_p99" ? "btn-primary" : "btn-secondary"}" data-cmp-metric="server_p99" type="button">p99 Motor</button>
              <button class="btn btn-sm ${chartMetric === "rps" ? "btn-primary" : "btn-secondary"}" data-cmp-metric="rps" type="button">TPS</button>
            </div>
          </div>
          <div class="card-body">
            <div class="chart-box"><canvas id="cmp-channel-chart"></canvas></div>
          </div>
        </div>

        <div class="card">
          <div class="card-header"><h2 class="card-title">Detalle por Canal</h2></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Canal</th>
                  <th class="num-col">Base p99</th>
                  <th class="num-col">Cand p99</th>
                  <th class="num-col">Δ p99 (ms)</th>
                  <th class="num-col">Δ %</th>
                  <th class="num-col">Base Motor p99</th>
                  <th class="num-col">Cand Motor p99</th>
                  <th class="num-col">Δ TPS</th>
                  <th>Cambio SLO</th>
                </tr>
              </thead>
              <tbody>
                ${(diff.channels || []).map((c) => {
                  const changeBadge = c.status_change === "PASS->FAIL"
                    ? `<span class="badge badge-fail">PASS → FAIL</span>`
                    : (c.status_change === "FAIL->PASS"
                      ? `<span class="badge badge-pass">FAIL → PASS</span>`
                      : `<span class="badge badge-neutral">SIN CAMBIO</span>`);
                  const deltaColor = c.delta_p99_ms > 5 ? "var(--status-fail)" : (c.delta_p99_ms < -5 ? "var(--status-pass)" : "inherit");
                  return `
                    <tr>
                      <td class="mono" style="font-weight:600;">${escapeHtml(c.channel)}</td>
                      <td class="num-col">${fmtMs(c.base_p99_ms)}</td>
                      <td class="num-col">${fmtMs(c.cand_p99_ms)}</td>
                      <td class="num-col" style="color:${deltaColor};font-weight:600;">${fmtSigned(c.delta_p99_ms, 1, " ms")}</td>
                      <td class="num-col" style="color:${deltaColor};">${fmtSigned(c.delta_p99_pct, 1, "%")}</td>
                      <td class="num-col">${c.base_server_p99_ms > 0 ? fmtMs(c.base_server_p99_ms) : "—"}</td>
                      <td class="num-col">${c.cand_server_p99_ms > 0 ? fmtMs(c.cand_server_p99_ms) : "—"}</td>
                      <td class="num-col">${fmtSigned(c.delta_rps, 2)}</td>
                      <td>${changeBadge}</td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
        </div>

        ${(diff.validators_diff || []).length > 0 ? `
          <div class="card">
            <div class="card-header"><h2 class="card-title">Diferencia de Validadores</h2></div>
            <div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Validador</th><th>Baseline</th><th>Candidate</th><th>Cambio</th></tr></thead>
                <tbody>
                  ${diff.validators_diff.map((v) => `
                    <tr>
                      <td class="mono" style="font-weight:600;">${escapeHtml(v.check)}</td>
                      <td>${v.base_passed === null ? "—" : statusBadgeHtml(v.base_passed ? "PASS" : "FAIL")}</td>
                      <td>${v.cand_passed === null ? "—" : statusBadgeHtml(v.cand_passed ? "PASS" : "FAIL")}</td>
                      <td><span class="badge ${v.status_change === "PASS->FAIL" ? "badge-fail" : (v.status_change === "FAIL->PASS" ? "badge-pass" : "badge-neutral")}">${escapeHtml(v.status_change)}</span></td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </div>
        ` : ""}
      `;

      outputEl.querySelectorAll("[data-cmp-metric]").forEach((btn) => {
        btn.addEventListener("click", () => {
          chartMetric = btn.getAttribute("data-cmp-metric");
          outputEl.querySelectorAll("[data-cmp-metric]").forEach((b) => {
            b.className = `btn btn-sm ${b === btn ? "btn-primary" : "btn-secondary"}`;
          });
          renderChannelChart(diff);
        });
      });

      renderChannelChart(diff);
    } catch (err) {
      outputEl.innerHTML = `<div class="banner banner-fail">Error al comparar: ${escapeHtml(err.message)}</div>`;
    }
  }

  swapBtn.addEventListener("click", () => {
    const tmp = baseSel.value;
    baseSel.value = candSel.value;
    candSel.value = tmp;
    executeCompare();
  });

  runBtn.addEventListener("click", () => executeCompare());

  exportBtn.addEventListener("click", () => {
    if (!currentDiff) return;
    const blob = new Blob([JSON.stringify(currentDiff, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `compare_${currentDiff.baseline_run}_vs_${currentDiff.candidate_run}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Comparativa exportada en JSON.", "pass");
  });

  await executeCompare();
}
