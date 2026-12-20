/**
 * Configuration, Credentials, and QA Seed view (#/config):
 * Sub-tabs: YAML Editor (grouped tree + live schema validation + save),
 * Environments & Credentials (masked secrets + health check), and QA Seed.
 */

import { api } from "../api.js";
import { escapeHtml, showToast } from "../ui.js";

export async function renderConfig(container) {
  container.innerHTML = `
    <div class="stack-md">
      <div class="section-header">
        <div>
          <h1 class="section-title">Configuración y Credenciales</h1>
          <p class="section-desc">Edición validada de perfiles YAML, credenciales de entorno (.env) y siembra QA.</p>
        </div>
      </div>

      <div class="tabs-bar">
        <button class="tab-btn active" data-cfg-tab="yaml" type="button">Archivos YAML</button>
        <button class="tab-btn" data-cfg-tab="creds" type="button">Entornos y Credenciales</button>
        <button class="tab-btn" data-cfg-tab="seed" type="button">Siembra QA (Seed)</button>
      </div>

      <div id="cfg-tab-panel"></div>
    </div>
  `;

  const panel = container.querySelector("#cfg-tab-panel");

  async function renderYamlTab() {
    panel.innerHTML = `<div class="card"><div class="card-body">Cargando archivos YAML...</div></div>`;
    let files = [];
    try {
      files = await api.listConfigs();
    } catch (err) {
      panel.innerHTML = `<div class="banner banner-fail">Error al listar configuraciones: ${escapeHtml(err.message)}</div>`;
      return;
    }

    const groups = { environments: [], mixes: [], scenarios: [], root: [] };
    for (const f of files) {
      if (f.startsWith("environments/")) groups.environments.push(f);
      else if (f.startsWith("mixes/")) groups.mixes.push(f);
      else if (f.startsWith("scenarios/")) groups.scenarios.push(f);
      else groups.root.push(f);
    }

    const renderGroup = (title, list) => list.length === 0 ? "" : `
      <div style="margin-bottom:12px;">
        <div class="form-label" style="text-transform:uppercase;font-size:10.5px;margin-bottom:4px;">${escapeHtml(title)}</div>
        <div style="display:flex;flex-direction:column;gap:2px;">
          ${list.map((f) => `
            <button class="btn btn-ghost btn-sm mono cfg-file-btn" data-path="${escapeHtml(f)}" type="button" style="justify-content:flex-start;text-align:left;">
              ${escapeHtml(f.split("/").pop())}
            </button>
          `).join("")}
        </div>
      </div>
    `;

    panel.innerHTML = `
      <div class="config-grid">
        <div class="card">
          <div class="card-header"><h3 class="card-title">Árbol de Configs</h3></div>
          <div class="card-body">
            ${renderGroup("Raíz", groups.root)}
            ${renderGroup("Entornos", groups.environments)}
            ${renderGroup("Mixes de Tráfico", groups.mixes)}
            ${renderGroup("Escenarios", groups.scenarios)}
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div class="row-gap">
              <h3 id="cfg-current-path" class="card-title mono">Selecciona un archivo</h3>
              <span id="cfg-dirty-badge" class="badge badge-warn hidden">Sin guardar</span>
            </div>
            <div class="row-gap">
              <button id="cfg-validate-btn" class="btn btn-secondary btn-sm" type="button" disabled>Validar YAML</button>
              <button id="cfg-save-btn" class="btn btn-primary btn-sm" type="button" disabled>Guardar cambios</button>
            </div>
          </div>
          <div class="card-body stack-md">
            <div id="cfg-val-banner" class="banner hidden"></div>
            <textarea id="cfg-editor" class="form-textarea code-editor" spellcheck="false" disabled></textarea>
          </div>
        </div>
      </div>
    `;

    let currentPath = "";
    let originalContent = "";
    const editor = panel.querySelector("#cfg-editor");
    const pathEl = panel.querySelector("#cfg-current-path");
    const dirtyBadge = panel.querySelector("#cfg-dirty-badge");
    const valBtn = panel.querySelector("#cfg-validate-btn");
    const saveBtn = panel.querySelector("#cfg-save-btn");
    const valBanner = panel.querySelector("#cfg-val-banner");

    async function openFile(relPath) {
      try {
        const res = await api.readConfig(relPath);
        currentPath = res.path;
        originalContent = res.content;
        pathEl.textContent = currentPath;
        editor.value = res.content;
        editor.disabled = false;
        valBtn.disabled = false;
        saveBtn.disabled = false;
        dirtyBadge.classList.add("hidden");
        valBanner.classList.add("hidden");
        panel.querySelectorAll(".cfg-file-btn").forEach((b) => {
          b.style.background = b.getAttribute("data-path") === relPath ? "var(--brand-accent-soft)" : "";
        });
      } catch (err) {
        showToast(`Error al leer ${relPath}: ${err.message}`, "fail");
      }
    }

    editor.addEventListener("input", () => {
      dirtyBadge.classList.toggle("hidden", editor.value === originalContent);
    });

    valBtn.addEventListener("click", async () => {
      if (!currentPath) return;
      try {
        const res = await api.validateConfig(currentPath, editor.value);
        valBanner.classList.remove("hidden", "banner-pass", "banner-fail");
        if (res.valid) {
          valBanner.classList.add("banner-pass");
          valBanner.textContent = `YAML válido${res.schema ? ` (Esquema ${res.schema} verificado)` : ""}.`;
        } else {
          valBanner.classList.add("banner-fail");
          valBanner.textContent = res.error || "YAML inválido.";
        }
      } catch (err) {
        showToast(`Error de validación: ${err.message}`, "fail");
      }
    });

    saveBtn.addEventListener("click", async () => {
      if (!currentPath) return;
      try {
        await api.updateConfig(currentPath, editor.value);
        originalContent = editor.value;
        dirtyBadge.classList.add("hidden");
        valBanner.classList.remove("hidden", "banner-fail");
        valBanner.classList.add("banner-pass");
        valBanner.textContent = `Cambios guardados en ${currentPath}.`;
        showToast(`Archivo ${currentPath} guardado.`, "pass");
      } catch (err) {
        valBanner.classList.remove("hidden", "banner-pass");
        valBanner.classList.add("banner-fail");
        valBanner.textContent = err.message;
        showToast(`No se pudo guardar: ${err.message}`, "fail");
      }
    });

    panel.querySelectorAll(".cfg-file-btn").forEach((btn) => {
      btn.addEventListener("click", () => openFile(btn.getAttribute("data-path")));
    });

    if (files.length > 0) {
      openFile(files[0]);
    }
  }

  async function renderCredsTab() {
    panel.innerHTML = `<div class="card"><div class="card-body">Cargando credenciales...</div></div>`;
    let creds;
    try {
      creds = await api.getCredentials();
    } catch (err) {
      panel.innerHTML = `<div class="banner banner-fail">Error al cargar credenciales: ${escapeHtml(err.message)}</div>`;
      return;
    }

    panel.innerHTML = `
      <div class="grid-2">
        <form id="creds-form" class="card">
          <div class="card-header"><h3 class="card-title">Credenciales de Entorno (.env)</h3></div>
          <div class="card-body stack-md">
            <div class="form-field">
              <label class="form-label" for="cred-target">TARGET_URL (override global opcional)</label>
              <input id="cred-target" class="form-input mono" type="url" value="${escapeHtml(creds.target_url || "")}" placeholder="http://10.128.0.8:8080" />
            </div>
            <div class="form-field">
              <label class="form-label" for="cred-tenant">DEMO_TENANT_ID</label>
              <input id="cred-tenant" class="form-input mono" type="text" value="${escapeHtml(creds.demo_tenant_id || "")}" placeholder="UUID del tenant" />
            </div>
            <div class="form-field">
              <label class="form-label" for="cred-key">DEMO_API_KEY (nueva clave para rotar)</label>
              <input id="cred-key" class="form-input mono" type="password" autocomplete="off" placeholder="Dejar vacío para mantener la clave actual" />
              <div style="font-size:12px;color:var(--text-muted);margin-top:4px;">
                Estado actual: <span class="mono">${creds.has_demo_key ? escapeHtml(creds.demo_api_key_masked) : "No configurada"}</span>
              </div>
            </div>
            <div class="row-gap" style="justify-content:flex-end;">
              <button class="btn btn-primary" type="submit">Guardar Credenciales</button>
            </div>
          </div>
        </form>

        <div class="card">
          <div class="card-header"><h3 class="card-title">Prueba de Conectividad SUT</h3></div>
          <div class="card-body stack-md">
            <div class="form-field">
              <label class="form-label" for="hc-url">URL del SUT a probar</label>
              <input id="hc-url" class="form-input mono" type="url" value="${escapeHtml(creds.target_url || "http://127.0.0.1:8000")}" />
            </div>
            <div>
              <button id="hc-test-btn" class="btn btn-secondary" type="button">Probar conexión (/health)</button>
            </div>
            <div id="hc-result" class="banner hidden"></div>
          </div>
        </div>
      </div>
    `;

    panel.querySelector("#creds-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await api.updateCredentials({
          target_url: panel.querySelector("#cred-target").value.trim(),
          demo_tenant_id: panel.querySelector("#cred-tenant").value.trim(),
          demo_api_key: panel.querySelector("#cred-key").value.trim() || null,
        });
        panel.querySelector("#cred-key").value = "";
        showToast(`Credenciales actualizadas (${res.demo_api_key_masked || "sin clave"}).`, "pass");
      } catch (err) {
        showToast(`Error al guardar credenciales: ${err.message}`, "fail");
      }
    });

    panel.querySelector("#hc-test-btn").addEventListener("click", async () => {
      const url = panel.querySelector("#hc-url").value.trim();
      const box = panel.querySelector("#hc-result");
      box.classList.remove("hidden", "banner-pass", "banner-fail");
      box.textContent = "Conectando...";
      try {
        const res = await api.healthCheck(url);
        if (res.ok) {
          box.classList.add("banner-pass");
          box.textContent = `HTTP ${res.status_code} OK en ${res.latency_ms} ms (${res.url})`;
        } else {
          box.classList.add("banner-fail");
          box.textContent = `Fallo HTTP ${res.status_code || "ERR"}: ${res.error || res.body || "Sin respuesta"}`;
        }
      } catch (err) {
        box.classList.add("banner-fail");
        box.textContent = err.message;
      }
    });
  }

  function renderSeedTab() {
    panel.innerHTML = `
      <div class="card" style="max-width:620px;">
        <div class="card-header"><h3 class="card-title">Siembra de Entorno QA (stressctl seed)</h3></div>
        <form id="seed-form" class="card-body stack-md">
          <div class="banner banner-warn">
            <div>La siembra crea tenants QA, API keys M2M y eventos sintéticos en PostgreSQL. Úsala únicamente en entornos locales o QA autorizados.</div>
          </div>
          <div class="form-grid">
            <div class="form-field">
              <label class="form-label" for="seed-env">Entorno</label>
              <select id="seed-env" class="form-select">
                <option value="local">local</option>
                <option value="pilot">pilot</option>
              </select>
            </div>
            <div class="form-field">
              <label class="form-label" for="seed-tenants">Número de Tenants (1..10)</label>
              <input id="seed-tenants" class="form-input mono" type="number" min="1" max="10" value="3" />
            </div>
            <div class="form-field full">
              <label class="form-label" for="seed-history">Eventos históricos de warmup por tenant</label>
              <input id="seed-history" class="form-input mono" type="number" min="0" max="50000" value="2000" />
            </div>
          </div>
          <div class="row-gap" style="justify-content:flex-end;">
            <button class="btn btn-primary" type="submit">Ejecutar Siembra QA</button>
          </div>
        </form>
      </div>
    `;

    panel.querySelector("#seed-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api.startSeed({
          env: panel.querySelector("#seed-env").value,
          tenants: Number(panel.querySelector("#seed-tenants").value || 3),
          history_events: Number(panel.querySelector("#seed-history").value || 2000),
        });
        showToast("Siembra iniciada. Redirigiendo al monitor SSE...", "pass");
        window.location.hash = "#/runner";
      } catch (err) {
        showToast(`No se pudo iniciar la siembra: ${err.message}`, "fail");
      }
    });
  }

  container.querySelectorAll("[data-cfg-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-cfg-tab");
      container.querySelectorAll("[data-cfg-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      if (tab === "yaml") renderYamlTab();
      else if (tab === "creds") renderCredsTab();
      else renderSeedTab();
    });
  });

  renderYamlTab();
}
