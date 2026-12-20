"""Generates a self-contained executive HTML report from summary.json."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Template

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8" />
<title>PreviTrace Stress Report — {{ s.run_id }}</title>
<style>
  body { font-family: system-ui, -apple-system, sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }
  h1, h2 { color: #f8fafc; }
  .badge { display: inline-block; padding: 6px 14px; border-radius: 999px; font-weight: 700; font-size: 14px; }
  .pass { background: #14532d; color: #86efac; border: 1px solid #22c55e; }
  .fail { background: #7f1d1d; color: #fca5a5; border: 1px solid #ef4444; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin: 16px 0; }
  .card { background: #1e293b; padding: 14px; border-radius: 10px; border: 1px solid #334155; }
  .card .label { font-size: 12px; color: #94a3b8; text-transform: uppercase; }
  .card .val { font-size: 22px; font-weight: 700; margin-top: 4px; color: #f8fafc; }
  table { width: 100%; border-collapse: collapse; margin: 14px 0; background: #1e293b; border-radius: 8px; overflow: hidden; }
  th, td { padding: 10px 12px; text-align: left; border-bottom: 1px solid #334155; font-size: 13px; }
  th { background: #0b1220; color: #94a3b8; font-weight: 600; }
  .ok { color: #4ade80; font-weight: 700; }
  .ko { color: #f87171; font-weight: 700; }
  .muted { color: #94a3b8; font-size: 12px; }
</style>
</head>
<body>
  <h1>Reporte de Estrés PreviTrace — {{ s.scenario.id }}: {{ s.scenario.name }}</h1>
  <p>
    <span class="badge {{ 'pass' if s.overall_passed else 'fail' }}">{{ s.overall_status }}</span>
    <span class="muted" style="margin-left:12px;">
      Run: {{ s.run_id }} | Mix: {{ s.scenario.mix }} | Shape: {{ s.scenario.shape }} | Target TPS: {{ s.scenario.target_tps }}
      {% if s.tag %} | Tag: {{ s.tag }}{% endif %}
    </span>
  </p>

  <div class="grid">
    <div class="card"><div class="label">Total Requests</div><div class="val">{{ s.aggregate.requests | default(0) }}</div></div>
    <div class="card"><div class="label">TPS Observado</div><div class="val">{{ s.aggregate.rps | default(0) }}</div></div>
    <div class="card"><div class="label">p95 Global</div><div class="val">{{ s.aggregate.p95_ms | default(0) }} ms</div></div>
    <div class="card"><div class="label">p99 Global</div><div class="val">{{ s.aggregate.p99_ms | default(0) }} ms</div></div>
    <div class="card"><div class="label">Fallos / 5xx</div><div class="val">{{ s.aggregate.failures | default(0) }} / {{ s.global_metrics.http_5xx_count }}</div></div>
    <div class="card"><div class="label">Modo Degradado</div><div class="val">{{ (s.global_metrics.degraded_ratio * 100) | round(2) }}%</div></div>
  </div>

  <h2>SLOs por Canal</h2>
  <table>
    <thead>
      <tr>
        <th>Canal</th><th>Reqs</th><th>RPS</th><th>Err %</th>
        <th>p50 (ms)</th><th>p95 (ms)</th><th>p99 (ms)</th>
        <th>Server p99 (ms)</th><th>SLO p99</th><th>Estado</th>
      </tr>
    </thead>
    <tbody>
      {% for ch in s.channels %}
      <tr>
        <td><code>{{ ch.channel }}</code></td>
        <td>{{ ch.requests }}</td>
        <td>{{ ch.rps }}</td>
        <td>{{ (ch.error_rate * 100) | round(3) }}%</td>
        <td>{{ ch.p50_ms }}</td>
        <td>{{ ch.p95_ms }}</td>
        <td>{{ ch.p99_ms }}</td>
        <td>{{ ch.server_p99_ms }}</td>
        <td>{{ ch.slo_p99_ms if ch.slo_p99_ms else '—' }}</td>
        <td class="{{ 'ok' if ch.passed else 'ko' }}">{{ 'PASS' if ch.passed else 'FAIL' }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>

  <h2>Validadores de Correctitud</h2>
  <table>
    <thead><tr><th>Validador</th><th>Estado</th><th>Detalle</th></tr></thead>
    <tbody>
      {% for v in s.validators %}
      <tr>
        <td><code>{{ v.check }}</code></td>
        <td class="{{ 'ok' if v.passed else 'ko' }}">{{ 'PASS' if v.passed else 'FAIL' }}</td>
        <td><code>{{ v }}</code></td>
      </tr>
      {% endfor %}
    </tbody>
  </table>

  <h2>Infraestructura: PostgreSQL, Colas pgmq y Sonda E2E</h2>
  <div class="grid">
    <div class="card"><div class="label">PG Max Activas / Total</div><div class="val">{{ s.postgres_peaks.max_active_conns }} / {{ s.postgres_peaks.max_total_conns }}</div></div>
    <div class="card"><div class="label">PG Max En Espera</div><div class="val">{{ s.postgres_peaks.max_waiting_conns }}</div></div>
    <div class="card"><div class="label">Tamaño Events / Decisions</div><div class="val">{{ s.postgres_peaks.final_events_mb }} / {{ s.postgres_peaks.final_decisions_mb }} MB</div></div>
    <div class="card"><div class="label">E2E Alerta p95</div><div class="val">{{ s.e2e_probe.p95_ms if s.e2e_probe.p95_ms is not none else 'N/A' }} ms</div></div>
  </div>
  {% if s.pgmq_peaks %}
  <table>
    <thead><tr><th>Cola pgmq</th><th>Profundidad Máx.</th><th>Edad Máx. Mensaje (s)</th></tr></thead>
    <tbody>
      {% for q, m in s.pgmq_peaks.items() %}
      <tr><td><code>{{ q }}</code></td><td>{{ m.max_queue_length }}</td><td>{{ m.max_oldest_age_sec }}</td></tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}
</body>
</html>
"""


def render_html_report(summary: dict[str, Any], output_path: Path) -> Path:
    html = Template(_HTML_TEMPLATE).render(s=summary)
    output_path.write_text(html, encoding="utf-8")
    return output_path
