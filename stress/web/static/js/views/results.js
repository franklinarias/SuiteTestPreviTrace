/**
 * Results Explorer view (#/results):
 * Search, status/scenario/target filters, sorting, multi-select A vs B comparison,
 * HTML report link, ZIP bundle download, and guarded delete.
 */

import { api } from "../api.js";
import {
  confirmModal,
  escapeHtml,
  fmtMs,
  fmtNum,
  fmtPct,
  iconSvg,
  showToast,
  statusBadgeHtml,
} from "../ui.js";

export async function renderResults(container) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando resultados...</div></div>`;

  let allRows = [];
  const selected = new Set();
  const filters = { query: "", status: "ALL", scenario: "ALL", target: "ALL", sortBy: "run_id", sortDir: "desc" };

  try {
    allRows = await api.listResults();
  } catch (err) {
    container.innerHTML = `<div class="banner banner-fail">Error al cargar resultados: ${escapeHtml(err.message)}</div>`;
    return;
  }

  const scenarios = [...new Set(allRows.map((r) => (r.scenario && r.scenario.id) || "").filter(Boolean))].sort();
  const targets = [...new Set(allRows.map((r) => (r.sut && r.sut.target_url) || "").filter(Boolean))].sort();

  container.innerHTML = `
    <div class="stack-md">
      <div class="section-header">
        <div>
          <h1 class="section-title">Explorador de Resultados</h1>
          <p class="section-desc">Historial completo de corridas con filtros, descarga de artefactos y selección A vs B.</p>
        </div>
        <div class="row-gap">
          <button id="results-compare-btn" class="btn btn-primary" type="button" disabled>
            ${iconSvg("compare", 14)} Comparar seleccionadas (0/2)
          </button>
          <a class="btn btn-secondary" href="#/runner">${iconSvg("play", 14)} Nueva Prueba</a>
        </div>
      </div>

      <div class="card">
        <div class="card-body">
          <div class="row-gap" style="justify-content:space-between;">
            <div class="row-gap" style="flex:1;min-width:260px;">
              <input id="res-search" class="form-input" style="max-width:280px;" type="search" placeholder="Buscar por run_id, tag o escenario..." />
              <select id="res-status" class="form-select" style="width:140px;">
                <option value="ALL">Estado: Todos</option>
                <option value="PASS">PASS</option>
                <option value="FAIL">FAIL</option>
              </select>
              <select id="res-scenario" class="form-select" style="width:160px;">
                <option value="ALL">Escenario: Todos</option>
                ${scenarios.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("")}
              </select>
              <select id="res-target" class="form-select" style="width:220px;">
                <option value="ALL">Target: Todos</option>
                ${targets.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join("")}
              </select>
              <select id="res-sort" class="form-select" style="width:180px;">
                <option value="run_id:desc">Orden: Más recientes</option>
                <option value="run_id:asc">Orden: Más antiguos</option>
                <option value="rps:desc">Orden: Mayor TPS</option>
                <option value="p99:asc">Orden: Menor p99</option>
                <option value="p99:desc">Orden: Mayor p99</option>
              </select>
            </div>
            <div id="res-count-label" class="mono" style="font-size:12px;color:var(--text-muted);"></div>
          </div>
        </div>

        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:36px;"></th>
                <th>Run ID / Tag</th>
                <th>Escenario</th>
                <th>Mix / Shape</th>
                <th>Target URL</th>
                <th class="num-col">Reqs</th>
                <th class="num-col">TPS</th>
                <th class="num-col">p50 / p95 / p99</th>
                <th class="num-col">5xx / 429</th>
                <th class="num-col">Detección</th>
                <th>Estado</th>
                <th style="text-align:right;">Acciones</th>
              </tr>
            </thead>
            <tbody id="res-tbody"></tbody>
          </table>
        </div>
      </div>
    </div>
  `;

  const compareBtn = container.querySelector("#results-compare-btn");
  const tbody = container.querySelector("#res-tbody");
  const countLabel = container.querySelector("#res-count-label");

  function updateCompareBtn() {
    const n = selected.size;
    compareBtn.disabled = n !== 2;
    compareBtn.innerHTML = `${iconSvg("compare", 14)} Comparar seleccionadas (${n}/2)`;
  }

  function getFilteredRows() {
    const q = filters.query.trim().toLowerCase();
    const list = allRows.filter((r) => {
      if (filters.status !== "ALL" && String(r.overall_status || "").toUpperCase() !== filters.status) return false;
      const scId = (r.scenario && r.scenario.id) || "";
      if (filters.scenario !== "ALL" && scId !== filters.scenario) return false;
      const targetUrl = (r.sut && r.sut.target_url) || "";
      if (filters.target !== "ALL" && targetUrl !== filters.target) return false;
      if (q) {
        const hay = `${r.run_id} ${r.tag || ""} ${scId} ${(r.scenario && r.scenario.name) || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = filters.sortDir === "asc" ? 1 : -1;
    list.sort((a, b) => {
      if (filters.sortBy === "rps") {
        return (((a.aggregate && a.aggregate.rps) || 0) - ((b.aggregate && b.aggregate.rps) || 0)) * dir;
      }
      if (filters.sortBy === "p99") {
        return (((a.aggregate && a.aggregate.p99_ms) || 0) - ((b.aggregate && b.aggregate.p99_ms) || 0)) * dir;
      }
      return String(a.run_id || "").localeCompare(String(b.run_id || "")) * dir;
    });
    return list;
  }

  function renderTable() {
    const rows = getFilteredRows();
    countLabel.textContent = `${rows.length} de ${allRows.length} corridas`;
    if (rows.length === 0) {
      tbody.innerHTML = `<tr><td colspan="12" class="empty-state">No se encontraron corridas con los filtros actuales.</td></tr>`;
      return;
    }

    tbody.innerHTML = rows.map((r) => {
      const agg = r.aggregate || {};
      const gm = r.global_metrics || {};
      const vh = r.validator_highlights || {};
      const checked = selected.has(r.run_id) ? "checked" : "";
      const recall = vh.detection_recall_pct !== null && vh.detection_recall_pct !== undefined
        ? fmtPct(vh.detection_recall_pct)
        : "—";

      return `
        <tr>
          <td>
            <input type="checkbox" class="res-select-cb" data-run-id="${escapeHtml(r.run_id)}" ${checked} aria-label="Seleccionar ${escapeHtml(r.run_id)}" />
          </td>
          <td>
            <a href="#/results/${encodeURIComponent(r.run_id)}" class="mono" style="font-weight:600;">${escapeHtml(r.run_id)}</a>
            ${r.tag ? `<div style="font-size:11px;color:var(--text-muted);">${escapeHtml(r.tag)}</div>` : ""}
          </td>
          <td>
            <span class="badge badge-neutral mono">${escapeHtml((r.scenario && r.scenario.id) || "—")}</span>
          </td>
          <td style="font-size:12px;color:var(--text-secondary);">
            ${escapeHtml((r.scenario && r.scenario.mix) || "—")} / ${escapeHtml((r.scenario && r.scenario.shape) || "—")}
          </td>
          <td class="mono" style="font-size:11.5px;color:var(--text-secondary);">${escapeHtml((r.sut && r.sut.target_url) || "—")}</td>
          <td class="num-col">${fmtNum(agg.requests)}</td>
          <td class="num-col">${fmtNum(agg.rps, 2)}</td>
          <td class="num-col">${fmtNum(agg.p50_ms, 0)} / ${fmtNum(agg.p95_ms, 0)} / <strong>${fmtNum(agg.p99_ms, 0)}</strong> ms</td>
          <td class="num-col">${fmtNum(gm.http_5xx_count || 0)} / ${fmtNum(gm.http_429_count || 0)}</td>
          <td class="num-col">${recall}</td>
          <td>${statusBadgeHtml(r.overall_status)}</td>
          <td style="text-align:right;white-space:nowrap;">
            <a class="btn btn-secondary btn-sm" href="#/results/${encodeURIComponent(r.run_id)}">Detalle</a>
            ${r.has_html_report ? `<a class="btn btn-ghost btn-sm" href="/api/results/${encodeURIComponent(r.run_id)}/report" target="_blank" rel="noopener">HTML</a>` : ""}
            <a class="btn btn-ghost btn-sm" href="/api/results/${encodeURIComponent(r.run_id)}/bundle" title="Descargar ZIP">${iconSvg("download", 14)}</a>
            <button class="btn btn-ghost btn-sm res-delete-btn" type="button" data-run-id="${escapeHtml(r.run_id)}" title="Eliminar corrida">${iconSvg("trash", 14)}</button>
          </td>
        </tr>
      `;
    }).join("");

    tbody.querySelectorAll(".res-select-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        const id = cb.getAttribute("data-run-id");
        if (cb.checked) {
          if (selected.size >= 2) {
            cb.checked = false;
            showToast("Selecciona exactamente 2 corridas para comparar.", "warn");
            return;
          }
          selected.add(id);
        } else {
          selected.delete(id);
        }
        updateCompareBtn();
      });
    });

    tbody.querySelectorAll(".res-delete-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.getAttribute("data-run-id");
        const ok = await confirmModal({
          title: "Eliminar corrida",
          message: `¿Seguro que deseas eliminar permanentemente la corrida "${id}" y todos sus artefactos?`,
          confirmLabel: "Eliminar",
          danger: true,
        });
        if (!ok) return;
        try {
          await api.deleteResult(id);
          allRows = allRows.filter((r) => r.run_id !== id);
          selected.delete(id);
          updateCompareBtn();
          renderTable();
          showToast(`Corrida ${id} eliminada.`, "pass");
        } catch (err) {
          showToast(`No se pudo eliminar: ${err.message}`, "fail");
        }
      });
    });
  }

  container.querySelector("#res-search").addEventListener("input", (e) => {
    filters.query = e.target.value;
    renderTable();
  });
  container.querySelector("#res-status").addEventListener("change", (e) => {
    filters.status = e.target.value;
    renderTable();
  });
  container.querySelector("#res-scenario").addEventListener("change", (e) => {
    filters.scenario = e.target.value;
    renderTable();
  });
  container.querySelector("#res-target").addEventListener("change", (e) => {
    filters.target = e.target.value;
    renderTable();
  });
  container.querySelector("#res-sort").addEventListener("change", (e) => {
    const [by, dir] = e.target.value.split(":");
    filters.sortBy = by;
    filters.sortDir = dir;
    renderTable();
  });

  compareBtn.addEventListener("click", () => {
    const ids = [...selected];
    if (ids.length === 2) {
      window.location.hash = `#/compare?baseline=${encodeURIComponent(ids[1])}&candidate=${encodeURIComponent(ids[0])}`;
    }
  });

  renderTable();
}
