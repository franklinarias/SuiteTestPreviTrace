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
  let filterTypology = "all";
  let filterDifficulty = "all";

  const typologies = Array.from(new Set(fraudPatterns.map(([, cfg]) => cfg.typology || "generic"))).sort();
  const difficulties = ["obvious", "stealth", "evasive", "negative_control"];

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
      const filtered = fraudPatterns.filter(([name, cfg]) => {
        const typ = cfg.typology || "generic";
        const diff = cfg.difficulty || "obvious";
        if (filterTypology !== "all" && typ !== filterTypology) return false;
        if (filterDifficulty !== "all" && diff !== filterDifficulty) return false;
        if (!q) return true;
        const chText = (cfg.channels || []).join(" ");
        return `${name} ${cfg.description || ""} ${typ} ${diff} ${chText}`.toLowerCase().includes(q);
      });

      const diffBadge = (diff, isNeg) => {
        if (isNeg || diff === "negative_control") return `<span class="badge badge-pass">negative_control</span>`;
        if (diff === "evasive") return `<span class="badge badge-fail">evasive</span>`;
        if (diff === "stealth") return `<span class="badge badge-warn">stealth</span>`;
        return `<span class="badge badge-neutral">${escapeHtml(diff || "obvious")}</span>`;
      };

      contentEl.innerHTML = `
        <div class="stack-md">
          <div class="card">
            <div class="card-body row-gap" style="flex-wrap:wrap;align-items:center;">
              <label style="font-size:12px;color:var(--text-secondary);">
                Tipología:
                <select id="fraud-filter-typology" class="form-input" style="display:inline-block;width:auto;margin-left:6px;">
                  <option value="all"${filterTypology === "all" ? " selected" : ""}>Todas (${fraudPatterns.length})</option>
                  ${typologies.map((t) => `<option value="${escapeHtml(t)}"${filterTypology === t ? " selected" : ""}>${escapeHtml(t)}</option>`).join("")}
                </select>
              </label>
              <label style="font-size:12px;color:var(--text-secondary);">
                Dificultad:
                <select id="fraud-filter-difficulty" class="form-input" style="display:inline-block;width:auto;margin-left:6px;">
                  <option value="all"${filterDifficulty === "all" ? " selected" : ""}>Todas</option>
                  ${difficulties.map((d) => `<option value="${escapeHtml(d)}"${filterDifficulty === d ? " selected" : ""}>${escapeHtml(d)}</option>`).join("")}
                </select>
              </label>
              <span style="margin-left:auto;font-size:12px;color:var(--text-muted);">Mostrando <strong class="mono">${filtered.length}</strong> de ${fraudPatterns.length} escenarios</span>
            </div>
          </div>

          <div class="grid-3">
            ${filtered.length === 0
              ? `<div class="card"><div class="card-body empty-state">Sin patrones que coincidan con los filtros.</div></div>`
              : filtered.map(([name, cfg]) => {
                const channels = (cfg.channels || []).map((c) => `<span class="badge badge-neutral mono">${escapeHtml(c)}</span>`).join(" ");
                const stepsCount = Array.isArray(cfg.steps) ? cfg.steps.length : 0;
                const expActs = (cfg.expected_actions || []).join(", ");
                return `
                  <div class="card">
                    <div class="card-header" style="flex-direction:column;align-items:flex-start;gap:6px;">
                      <div style="display:flex;width:100%;justify-content:space-between;align-items:center;gap:8px;">
                        <h3 class="card-title mono" style="font-size:13px;">${escapeHtml(name)}</h3>
                        ${diffBadge(cfg.difficulty, cfg.is_negative_control)}
                      </div>
                      <div class="row-gap" style="flex-wrap:wrap;gap:4px;">
                        <span class="badge badge-info">${escapeHtml(cfg.typology || "generic")}</span>
                        ${channels}
                        ${cfg.is_negative_control ? `<span class="badge badge-pass">Control Negativo</span>` : ""}
                      </div>
                    </div>
                    <div class="card-body stack-sm" style="font-size:12.5px;color:var(--text-secondary);">
                      <div>${escapeHtml(cfg.description || "Sin descripción.")}</div>
                      <div class="mono" style="font-size:11.5px;color:var(--text-muted);">
                        Esperado: <strong>${escapeHtml(expActs || "—")}</strong> · Pasos: <strong>${stepsCount}</strong> · Peso: <strong>${fmtNum(cfg.weight || 10)}</strong>
                      </div>
                    </div>
                  </div>
                `;
              }).join("")}
          </div>
        </div>
      `;

      const typSel = contentEl.querySelector("#fraud-filter-typology");
      const diffSel = contentEl.querySelector("#fraud-filter-difficulty");
      if (typSel) {
        typSel.addEventListener("change", (e) => {
          filterTypology = e.target.value;
          renderTab();
        });
      }
      if (diffSel) {
        diffSel.addEventListener("change", (e) => {
          filterDifficulty = e.target.value;
          renderTab();
        });
      }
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
