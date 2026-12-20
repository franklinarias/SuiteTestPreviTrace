/**
 * Scenarios, Load Levels, SLO Profiles, and Fraud Patterns Catalog view (#/catalog).
 */

import { api } from "../api.js";
import { escapeHtml, fmtNum, fmtPct, iconSvg } from "../ui.js";

export async function renderCatalog(container, appState) {
  container.innerHTML = `<div class="card"><div class="card-body">Cargando catálogo de ingeniería...</div></div>`;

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

  const scenarios = Object.entries(cat.scenarios || {}).map(([key, sc]) => ({ key, ...sc }));
  const levels = Object.entries(cat.levels || {}).map(([key, lv]) => ({ key, ...lv }));
  const slos = cat.slos || {};
  const fraudPatterns = Object.entries(cat.fraud_patterns || {});

  let activeTab = "scenarios";
  let search = "";

  container.innerHTML = `
    <div class="stack-md">
      <div class="section-header">
        <div>
          <h1 class="section-title">Catálogo de Escenarios y Perfiles</h1>
          <p class="section-desc">Referencia operativa de escenarios S01..S20, niveles de carga L0..L7, SLOs y patrones de fraude.</p>
        </div>
        <input id="cat-search" class="form-input" style="max-width:280px;" type="search" placeholder="Filtrar catálogo..." />
      </div>

      <div class="tabs-bar">
        <button class="tab-btn active" data-tab="scenarios" type="button">Escenarios (${scenarios.length})</button>
        <button class="tab-btn" data-tab="levels" type="button">Niveles (${levels.length})</button>
        <button class="tab-btn" data-tab="slos" type="button">Perfiles SLO (${Object.keys(slos).length})</button>
        <button class="tab-btn" data-tab="fraud" type="button">Patrones de Fraude (${fraudPatterns.length})</button>
      </div>

      <div id="cat-content"></div>
    </div>
  `;

  const contentEl = container.querySelector("#cat-content");

  function renderTab() {
    const q = search.trim().toLowerCase();

    if (activeTab === "scenarios") {
      const list = scenarios.filter((sc) => {
        if (!q) return true;
        return `${sc.id} ${sc.key} ${sc.name} ${sc.description} ${sc.mix} ${sc.shape}`.toLowerCase().includes(q);
      });
      contentEl.innerHTML = `
        <div class="card">
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Nombre / Descripción</th>
                  <th>Mix</th>
                  <th>Shape</th>
                  <th>Nivel</th>
                  <th style="text-align:right;">Acción</th>
                </tr>
              </thead>
              <tbody>
                ${list.length === 0
                  ? `<tr><td colspan="6" class="empty-state">Sin coincidencias.</td></tr>`
                  : list.map((sc) => {
                    const lvl = sc.level_from ? `${sc.level_from} -> ${sc.level_to}` : sc.level;
                    return `
                      <tr>
                        <td class="mono" style="font-weight:700;">${escapeHtml(sc.id)}</td>
                        <td>
                          <div style="font-weight:600;">${escapeHtml(sc.name)}</div>
                          <div style="font-size:12px;color:var(--text-muted);">${escapeHtml(sc.description || "")}</div>
                        </td>
                        <td class="mono" style="font-size:12px;">${escapeHtml(sc.mix)}</td>
                        <td><span class="badge badge-neutral">${escapeHtml(sc.shape)}</span></td>
                        <td class="mono">${escapeHtml(lvl)}</td>
                        <td style="text-align:right;">
                          <a class="btn btn-primary btn-sm" href="#/runner?scenario=${encodeURIComponent(sc.id)}">
                            ${iconSvg("play", 13)} Cargar en Ejecutor
                          </a>
                        </td>
                      </tr>
                    `;
                  }).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } else if (activeTab === "levels") {
      contentEl.innerHTML = `
        <div class="card">
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Nivel</th>
                  <th>Nombre</th>
                  <th class="num-col">Target TPS</th>
                  <th class="num-col">Usuarios</th>
                  <th class="num-col">Spawn Rate</th>
                  <th class="num-col">Duración (s)</th>
                  <th>Descripción</th>
                </tr>
              </thead>
              <tbody>
                ${levels.map((lv) => `
                  <tr>
                    <td class="mono" style="font-weight:700;">${escapeHtml(lv.key)}</td>
                    <td style="font-weight:600;">${escapeHtml(lv.name)}</td>
                    <td class="num-col">${fmtNum(lv.target_tps, 1)}</td>
                    <td class="num-col">${fmtNum(lv.users)}</td>
                    <td class="num-col">${fmtNum(lv.spawn_rate, 1)}</td>
                    <td class="num-col">${fmtNum(lv.duration_s)}</td>
                    <td style="color:var(--text-secondary);font-size:12.5px;">${escapeHtml(lv.description || "")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } else if (activeTab === "slos") {
      contentEl.innerHTML = `
        <div class="stack-md">
          ${Object.entries(slos).map(([profName, prof]) => `
            <div class="card">
              <div class="card-header">
                <h3 class="card-title">Perfil SLO: <span class="mono">${escapeHtml(profName)}</span></h3>
                <div class="row-gap" style="font-size:12px;color:var(--text-secondary);">
                  <span>Max 5xx: <strong class="mono">${fmtNum(prof.max_5xx_count)}</strong></span>
                  <span>Max Degradado: <strong class="mono">${fmtPct((prof.max_degraded_ratio || 0) * 100, 2)}</strong></span>
                </div>
              </div>
              <div class="table-wrap">
                <table class="data-table">
                  <thead>
                    <tr>
                      <th>Canal</th>
                      <th class="num-col">SLO p95 (ms)</th>
                      <th class="num-col">SLO p99 (ms)</th>
                      <th class="num-col">Max Error Rate</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${Object.entries(prof.channels || {}).map(([chName, ch]) => `
                      <tr>
                        <td class="mono">${escapeHtml(chName)}</td>
                        <td class="num-col">${fmtNum(ch.p95_ms, 0)} ms</td>
                        <td class="num-col">${fmtNum(ch.p99_ms, 0)} ms</td>
                        <td class="num-col">${fmtPct((ch.max_error_rate || 0) * 100, 2)}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            </div>
          `).join("")}
        </div>
      `;
    } else {
      contentEl.innerHTML = `
        <div class="grid-3">
          ${fraudPatterns.map(([name, cfg]) => `
            <div class="card">
              <div class="card-header">
                <h3 class="card-title mono">${escapeHtml(name)}</h3>
              </div>
              <div class="card-body">
                <pre class="mono" style="margin:0;font-size:11.5px;white-space:pre-wrap;color:var(--text-secondary);">${escapeHtml(JSON.stringify(cfg, null, 2))}</pre>
              </div>
            </div>
          `).join("")}
        </div>
      `;
    }
  }

  container.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.getAttribute("data-tab");
      container.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderTab();
    });
  });

  container.querySelector("#cat-search").addEventListener("input", (e) => {
    search = e.target.value;
    renderTab();
  });

  renderTab();
}
