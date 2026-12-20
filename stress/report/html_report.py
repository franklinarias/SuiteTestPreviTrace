"""Generates a self-contained, A4/PDF-printable executive HTML report with inline SVG charts."""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

from jinja2 import Environment
from markupsafe import Markup

from stress.report.timeseries import load_run_timeseries

_ACTION_COLORS: dict[str, str] = {
    "APPROVE": "#059669",
    "OK": "#0284C7",
    "MATCH": "#38BDF8",
    "REVIEW": "#D97706",
    "CHALLENGE": "#4F46E5",
    "MISMATCH": "#EA580C",
    "BLOCK": "#DC2626",
}


def _build_executive_narrative(summary: dict[str, Any], peak_rps: float | None = None) -> str:
    agg = summary.get("aggregate", {}) or {}
    gm = summary.get("global_metrics", {}) or {}
    channels = summary.get("channels", []) or []
    reqs = int(agg.get("requests", 0) or 0)
    rps = float(agg.get("rps", 0.0) or 0.0)
    p50 = float(agg.get("p50_ms", 0.0) or 0.0)
    p95 = float(agg.get("p95_ms", 0.0) or 0.0)
    p99 = float(agg.get("p99_ms", 0.0) or 0.0)
    c_5xx = int(gm.get("http_5xx_count", 0) or 0)
    c_429 = int(gm.get("http_429_count", 0) or 0)
    deg_pct = round(float(gm.get("degraded_ratio", 0.0) or 0.0) * 100.0, 2)
    failed_ch = [c["channel"] for c in channels if not c.get("passed", True)]

    peak_part = f" (pico {peak_rps:.2f} TPS)" if peak_rps and peak_rps > rps else ""
    parts = [
        f"Se procesaron {reqs:,} transacciones a {rps:.2f} TPS promedio{peak_part}, "
        f"con latencias globales p50={p50:.1f} ms, p95={p95:.1f} ms y p99={p99:.1f} ms.",
        f"Se registraron {c_5xx} errores HTTP 5xx, {c_429} respuestas 429 (rate-limit) "
        f"y {deg_pct:.2f}% de respuestas en modo degradado.",
    ]
    if summary.get("overall_passed"):
        parts.append("Todos los canales y validadores cumplieron los umbrales SLO definidos.")
    elif failed_ch:
        parts.append(f"Canales fuera de presupuesto SLO: {', '.join(failed_ch)}.")
    else:
        parts.append("El veredicto global resultó FAIL por reglas globales o validadores.")
    return " ".join(parts)


def _svg_timeseries_chart(history: list[dict[str, Any]]) -> Markup:
    """Render an inline SVG dual-metric line chart for TPS and p95/p99 latency over time."""
    if len(history) < 2:
        return Markup(
            '<div class="svg-empty">Sin serie temporal suficiente (locust_stats_history.csv no disponible).</div>'
        )

    w, h = 760, 210
    pad_l, pad_r, pad_t, pad_b = 48, 52, 18, 30
    pw = w - pad_l - pad_r
    ph = h - pad_t - pad_b

    n = len(history)
    max_rps = max((float(p.get("rps", 0.0)) for p in history), default=1.0) or 1.0
    max_lat = max((max(float(p.get("p99_ms", 0.0)), float(p.get("p95_ms", 0.0))) for p in history), default=1.0) or 1.0

    def x_pos(i: int) -> float:
        return pad_l + (i / (n - 1)) * pw

    def y_rps(val: float) -> float:
        return pad_t + ph - (val / max_rps) * ph

    def y_lat(val: float) -> float:
        return pad_t + ph - (val / max_lat) * ph

    rps_pts = " ".join(f"{x_pos(i):.1f},{y_rps(float(p.get('rps', 0.0))):.1f}" for i, p in enumerate(history))
    p95_pts = " ".join(f"{x_pos(i):.1f},{y_lat(float(p.get('p95_ms', 0.0))):.1f}" for i, p in enumerate(history))
    p99_pts = " ".join(f"{x_pos(i):.1f},{y_lat(float(p.get('p99_ms', 0.0))):.1f}" for i, p in enumerate(history))

    area_pts = f"{pad_l:.1f},{pad_t + ph:.1f} {rps_pts} {pad_l + pw:.1f},{pad_t + ph:.1f}"

    grid_lines: list[str] = []
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        y = pad_t + ph * (1.0 - frac)
        rps_lbl = f"{max_rps * frac:.1f}"
        lat_lbl = f"{max_lat * frac:.0f}"
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#E2E8F0" stroke-width="1"/>'
            f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" font-size="9.5" fill="#64748B">{rps_lbl}</text>'
            f'<text x="{w - pad_r + 6}" y="{y + 3:.1f}" text-anchor="start" font-size="9.5" fill="#64748B">{lat_lbl}</text>'
        )

    t_end = float(history[-1].get("elapsed_s", 0.0))
    x_ticks = [
        f'<text x="{pad_l}" y="{h - 8}" text-anchor="start" font-size="9.5" fill="#64748B">0s</text>',
        f'<text x="{pad_l + pw / 2:.1f}" y="{h - 8}" text-anchor="middle" font-size="9.5" fill="#64748B">{t_end / 2:.0f}s</text>',
        f'<text x="{w - pad_r}" y="{h - 8}" text-anchor="end" font-size="9.5" fill="#64748B">{t_end:.0f}s</text>',
    ]

    svg = f"""<svg viewBox="0 0 {w} {h}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Curva TPS y Latencia">
  {"".join(grid_lines)}
  {"".join(x_ticks)}
  <polygon points="{area_pts}" fill="rgba(2,132,199,0.10)"/>
  <polyline fill="none" stroke="#0284C7" stroke-width="2" points="{rps_pts}"/>
  <polyline fill="none" stroke="#D97706" stroke-width="1.5" stroke-dasharray="4,3" points="{p95_pts}"/>
  <polyline fill="none" stroke="#DC2626" stroke-width="1.8" points="{p99_pts}"/>
  <text x="{pad_l}" y="11" font-size="9.5" font-weight="600" fill="#0284C7">TPS (eje izq.)</text>
  <text x="{w - pad_r}" y="11" text-anchor="end" font-size="9.5" font-weight="600" fill="#DC2626">Latencia ms: p99 sólido / p95 punteado (eje der.)</text>
</svg>"""
    return Markup(svg)


def _svg_channel_bars(channels: list[dict[str, Any]]) -> Markup:
    """Render an inline SVG horizontal bar chart comparing Client p99, Server p99, and SLO p99."""
    if not channels:
        return Markup('<div class="svg-empty">Sin canales registrados.</div>')

    row_h = 30
    pad_l, pad_r, pad_t, pad_b = 155, 70, 22, 14
    w = 760
    h = pad_t + len(channels) * row_h + pad_b
    pw = w - pad_l - pad_r

    max_val = 10.0
    for c in channels:
        max_val = max(
            max_val,
            float(c.get("p99_ms", 0.0) or 0.0),
            float(c.get("server_p99_ms", 0.0) or 0.0),
            float(c.get("slo_p99_ms", 0.0) or 0.0),
        )

    rows_svg: list[str] = []
    for idx, c in enumerate(channels):
        y = pad_t + idx * row_h
        name = escape(str(c.get("channel", "")))
        p99 = float(c.get("p99_ms", 0.0) or 0.0)
        sp99 = float(c.get("server_p99_ms", 0.0) or 0.0)
        slo = float(c.get("slo_p99_ms", 0.0) or 0.0)
        passed = bool(c.get("passed", True))

        w_p99 = (p99 / max_val) * pw
        w_sp99 = (sp99 / max_val) * pw
        bar_color = "#0F4C81" if passed else "#DC2626"

        slo_mark = ""
        if slo > 0:
            x_slo = pad_l + (slo / max_val) * pw
            slo_mark = f'<line x1="{x_slo:.1f}" y1="{y + 2}" x2="{x_slo:.1f}" y2="{y + 22}" stroke="#D97706" stroke-width="2" stroke-dasharray="2,2"/>'

        rows_svg.append(
            f'<text x="{pad_l - 8}" y="{y + 15}" text-anchor="end" font-size="10.5" font-family="ui-monospace,monospace" fill="#0F172A">{name}</text>'
            f'<rect x="{pad_l}" y="{y + 4}" width="{pw}" height="16" rx="3" fill="#F1F5F9"/>'
            f'<rect x="{pad_l}" y="{y + 4}" width="{w_p99:.1f}" height="10" rx="2" fill="{bar_color}"/>'
            f'<rect x="{pad_l}" y="{y + 15}" width="{w_sp99:.1f}" height="5" rx="1.5" fill="#059669"/>'
            f"{slo_mark}"
            f'<text x="{pad_l + pw + 6}" y="{y + 15}" font-size="10" font-family="ui-monospace,monospace" fill="#334155">{p99:.0f} ms</text>'
        )

    svg = f"""<svg viewBox="0 0 {w} {h}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Comparativa p99 por canal">
  <text x="{pad_l}" y="13" font-size="9.5" fill="#0F4C81" font-weight="600">■ Cliente p99</text>
  <text x="{pad_l + 90}" y="13" font-size="9.5" fill="#059669" font-weight="600">■ Motor p99</text>
  <text x="{pad_l + 175}" y="13" font-size="9.5" fill="#D97706" font-weight="600">┆ Umbral SLO p99</text>
  {"".join(rows_svg)}
</svg>"""
    return Markup(svg)


def _svg_action_distribution(actions: dict[str, Any]) -> Markup:
    """Render an inline SVG stacked horizontal bar + legend for fraud engine actions."""
    items = [(str(k), int(v)) for k, v in (actions or {}).items() if int(v) > 0]
    total = sum(v for _, v in items)
    if total <= 0:
        return Markup('<div class="svg-empty">Sin distribución de decisiones registrada.</div>')

    items.sort(key=lambda kv: kv[1], reverse=True)
    w, h = 760, 58
    bar_x, bar_y, bar_w, bar_h = 0, 4, 760, 20

    rects: list[str] = []
    legends: list[str] = []
    cur_x = float(bar_x)
    leg_x = 0.0

    for action, count in items:
        frac = count / total
        seg_w = frac * bar_w
        color = _ACTION_COLORS.get(action, "#64748B")
        rects.append(f'<rect x="{cur_x:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="{bar_h}" fill="{color}"/>')
        cur_x += seg_w

        lbl = f"{action}: {count:,} ({frac * 100:.1f}%)"
        if leg_x < w - 90:
            legends.append(
                f'<rect x="{leg_x:.1f}" y="36" width="9" height="9" rx="2" fill="{color}"/>'
                f'<text x="{leg_x + 13:.1f}" y="44" font-size="10" font-family="ui-monospace,monospace" fill="#334155">{escape(lbl)}</text>'
            )
            leg_x += max(115.0, len(lbl) * 6.4 + 22.0)

    svg = f"""<svg viewBox="0 0 {w} {h}" width="100%" height="auto" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Distribución de decisiones">
  <clipPath id="act-clip"><rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4"/></clipPath>
  <g clip-path="url(#act-clip)">{"".join(rects)}</g>
  {"".join(legends)}
</svg>"""
    return Markup(svg)


def _build_detection_context(summary: dict[str, Any]) -> dict[str, Any] | None:
    """Extract detection validator details and build Channel x Typology coverage matrix."""
    det: dict[str, Any] | None = None
    for v in summary.get("validators") or []:
        if isinstance(v, dict) and v.get("check") == "detection":
            det = v
            break
    if det is None:
        return None

    cm = det.get("confusion_matrix")
    has_cm = isinstance(cm, dict) and all(k in cm for k in ("tp", "fp", "tn", "fn"))
    by_pattern = det.get("by_pattern") or {}
    by_difficulty = det.get("by_difficulty") or {}

    # Build Channel x Typology coverage matrix from by_pattern
    channels_set: set[str] = set()
    typologies_set: set[str] = set()
    cell_acc: dict[tuple[str, str], dict[str, Any]] = {}
    for _pat_name, pdata in by_pattern.items():
        if not isinstance(pdata, dict):
            continue
        ch = str(pdata.get("channel") or "unknown")
        typ = str(pdata.get("typology") or ("negative_control" if pdata.get("is_negative_control") else "generic"))
        channels_set.add(ch)
        typologies_set.add(typ)
        cell = cell_acc.setdefault(
            (ch, typ),
            {"patterns": 0, "tp": 0, "fn": 0, "tn": 0, "fp": 0, "detected": 0, "total": 0},
        )
        cell["patterns"] += 1
        cell["tp"] += int(pdata.get("tp", pdata.get("detected", 0)) or 0)
        cell["fn"] += int(pdata.get("fn", max(0, int(pdata.get("total", 0) or 0) - int(pdata.get("detected", 0) or 0))) or 0)
        cell["tn"] += int(pdata.get("tn", 0) or 0)
        cell["fp"] += int(pdata.get("fp", 0) or 0)
        cell["detected"] += int(pdata.get("detected", 0) or 0)
        cell["total"] += int(pdata.get("total", 0) or 0)

    cov_channels = sorted(channels_set)
    cov_typologies = sorted(typologies_set)
    cov_rows: list[dict[str, Any]] = []
    for ch in cov_channels:
        cells: list[dict[str, Any]] = []
        for typ in cov_typologies:
            raw = cell_acc.get((ch, typ))
            if not raw:
                cells.append({"empty": True})
            else:
                pos_n = raw["tp"] + raw["fn"]
                neg_n = raw["tn"] + raw["fp"]
                if typ == "negative_control" and neg_n > 0:
                    fpr = round(100.0 * raw["fp"] / neg_n, 1)
                    status = "ok" if fpr <= 2.0 else "ko"
                    label = f"FPR {fpr}% ({raw['patterns']})"
                elif pos_n > 0:
                    rec = round(100.0 * raw["tp"] / pos_n, 1)
                    status = "ok" if rec >= 75.0 else ("warn" if rec >= 50.0 else "ko")
                    label = f"{rec}% ({raw['patterns']})"
                else:
                    rec = round(100.0 * raw["detected"] / max(1, raw["total"]), 1)
                    status = "ok" if rec >= 75.0 else "ko"
                    label = f"{rec}% ({raw['patterns']})"
                cells.append({"empty": False, "label": label, "status": status})
        cov_rows.append({"channel": ch, "cells": cells})

    return {
        "raw": det,
        "has_cm": has_cm,
        "cm": cm if has_cm else None,
        "precision_pct": det.get("precision_pct"),
        "recall_pct": det.get("recall_pct", det.get("overall_recall_pct")),
        "fpr_pct": det.get("fpr_pct"),
        "f1_pct": det.get("f1_pct"),
        "rule_match_rate_pct": det.get("rule_match_rate_pct"),
        "by_pattern": by_pattern,
        "by_difficulty": by_difficulty,
        "sla_results": det.get("sla_results") or {},
        "cov_typologies": cov_typologies,
        "cov_rows": cov_rows,
    }


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>PreviTrace Executive Report — {{ s.run_id }}</title>
<style>
  @page { size: A4; margin: 14mm; }
  *, *::before, *::after { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 24px;
    background: #F4F6F9;
    color: #0F172A;
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 13px;
    line-height: 1.5;
  }
  .page { max-width: 980px; margin: 0 auto; }
  .mono, code { font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
  table, td, th, .kpi-val { font-variant-numeric: tabular-nums; }

  .header {
    background: #0B192C;
    color: #F8FAFC;
    border-radius: 10px;
    padding: 18px 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin-bottom: 16px;
    break-inside: avoid;
  }
  .brand { display: flex; align-items: center; gap: 12px; }
  .brand-title { font-size: 17px; font-weight: 700; letter-spacing: -0.01em; }
  .brand-sub { font-size: 11px; color: #94A3B8; text-transform: uppercase; letter-spacing: 0.05em; }
  .header-meta { text-align: right; font-size: 11.5px; color: #CBD5E1; }

  .badge {
    display: inline-block;
    padding: 4px 12px;
    border-radius: 999px;
    font-weight: 700;
    font-size: 12px;
    letter-spacing: 0.04em;
  }
  .badge-pass { background: rgba(5,150,105,0.16); color: #059669; border: 1px solid #059669; }
  .badge-fail { background: rgba(220,38,38,0.16); color: #DC2626; border: 1px solid #DC2626; }
  .header .badge-pass { background: #059669; color: #FFFFFF; }
  .header .badge-fail { background: #DC2626; color: #FFFFFF; }

  .summary-box {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-left: 4px solid #0F4C81;
    border-radius: 8px;
    padding: 14px 18px;
    margin-bottom: 16px;
    break-inside: avoid;
  }
  .summary-box h2 { margin: 0 0 6px; font-size: 13px; text-transform: uppercase; letter-spacing: 0.05em; color: #0F4C81; }
  .summary-box p { margin: 0; color: #334155; font-size: 13.5px; }

  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(6, minmax(0, 1fr));
    gap: 10px;
    margin-bottom: 16px;
    break-inside: avoid;
  }
  .kpi {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 8px;
    padding: 11px 12px;
  }
  .kpi-label { font-size: 10px; font-weight: 600; text-transform: uppercase; color: #64748B; letter-spacing: 0.04em; }
  .kpi-val { font-size: 18px; font-weight: 700; color: #0F172A; margin-top: 3px; }
  .kpi-sub { font-size: 11px; color: #64748B; margin-top: 2px; }

  .section {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 16px 18px;
    margin-bottom: 16px;
    break-inside: avoid;
  }
  .section h2 {
    margin: 0 0 12px;
    font-size: 14px;
    font-weight: 700;
    color: #0F172A;
    border-bottom: 1px solid #E2E8F0;
    padding-bottom: 8px;
  }
  .svg-empty { color: #64748B; font-size: 12px; padding: 12px 0; text-align: center; }

  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th, td { padding: 8px 10px; text-align: left; border-bottom: 1px solid #E2E8F0; }
  th { background: #F8FAFC; color: #475569; font-size: 10.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; }
  tr { break-inside: avoid; }
  .num { text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .ok { color: #059669; font-weight: 700; }
  .warn { color: #D97706; font-weight: 700; }
  .ko { color: #DC2626; font-weight: 700; }
  .cm-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin-bottom: 12px; }
  .cov-ok { background: rgba(5,150,105,0.10); color: #059669; font-weight: 600; text-align: center; }
  .cov-warn { background: rgba(217,119,6,0.12); color: #B45309; font-weight: 600; text-align: center; }
  .cov-ko { background: rgba(220,38,38,0.10); color: #DC2626; font-weight: 600; text-align: center; }
  .cov-empty { color: #94A3B8; text-align: center; }

  .infra-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
  .footer {
    margin-top: 18px;
    padding-top: 10px;
    border-top: 1px solid #CBD5E1;
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    color: #64748B;
    break-inside: avoid;
  }

  @media print {
    body { background: #FFFFFF; padding: 0; }
    .page { max-width: none; }
    .header { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    .badge, rect, polygon { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  }
  @media (max-width: 800px) {
    .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .infra-grid, .cm-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  }
</style>
</head>
<body>
<div class="page">
  <header class="header">
    <div class="brand">
      <svg width="36" height="36" viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
        <rect width="32" height="32" rx="8" fill="#0F4C81" />
        <path d="M16 5L25 9V15.5C25 21.2 21.1 25.8 16 27.5C10.9 25.8 7 21.2 7 15.5V9L16 5Z" stroke="#38BDF8" stroke-width="2" stroke-linejoin="round" />
        <path d="M10.5 16.5H13.5L15.2 12.5L17.4 19.5L19 16.5H21.5" stroke="#F8FAFC" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
      <div>
        <div class="brand-title">PreviTrace — Reporte Ejecutivo de Rendimiento</div>
        <div class="brand-sub">{{ s.scenario.id }} · {{ s.scenario.name }}</div>
      </div>
    </div>
    <div class="header-meta">
      <div style="margin-bottom:4px;">
        <span class="badge {{ 'badge-pass' if s.overall_passed else 'badge-fail' }}">{{ s.overall_status }}</span>
      </div>
      <div class="mono">{{ s.run_id }}{% if s.tag %} · {{ s.tag }}{% endif %}</div>
      <div>{{ generated_utc }} · Target: {{ s.sut.target_url | default('N/A') }}</div>
    </div>
  </header>

  <section class="summary-box">
    <h2>Resumen Ejecutivo</h2>
    <p>{{ narrative }}</p>
  </section>

  <div class="kpi-grid">
    <div class="kpi">
      <div class="kpi-label">Total Requests</div>
      <div class="kpi-val">{{ "{:,}".format(s.aggregate.requests | default(0)) }}</div>
      <div class="kpi-sub">Mix: {{ s.scenario.mix }}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">TPS Observado</div>
      <div class="kpi-val">{{ "%.2f"|format(s.aggregate.rps | default(0)) }}</div>
      <div class="kpi-sub">Meta: {{ s.scenario.target_tps }} TPS</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">p50 / p95 Global</div>
      <div class="kpi-val">{{ "%.1f"|format(s.aggregate.p95_ms | default(0)) }} ms</div>
      <div class="kpi-sub">p50: {{ "%.1f"|format(s.aggregate.p50_ms | default(0)) }} ms</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">p99 Global</div>
      <div class="kpi-val">{{ "%.1f"|format(s.aggregate.p99_ms | default(0)) }} ms</div>
      <div class="kpi-sub">Max: {{ "%.1f"|format(s.aggregate.max_ms | default(0)) }} ms</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Errores 5xx / 429</div>
      <div class="kpi-val">{{ s.global_metrics.http_5xx_count | default(0) }} / {{ s.global_metrics.http_429_count | default(0) }}</div>
      <div class="kpi-sub">Fallos Locust: {{ s.aggregate.failures | default(0) }}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Modo Degradado</div>
      <div class="kpi-val">{{ "%.2f"|format((s.global_metrics.degraded_ratio | default(0)) * 100) }}%</div>
      <div class="kpi-sub">{{ s.global_metrics.degraded_count | default(0) }} eventos</div>
    </div>
  </div>

  <section class="section">
    <h2>1. Evolución de Throughput (TPS) y Latencia (p95 / p99)</h2>
    {{ svg_timeseries }}
  </section>

  <section class="section">
    <h2>2. Comparativa Cliente vs Motor vs SLO (p99 por Canal)</h2>
    {{ svg_channels }}
  </section>

  <section class="section">
    <h2>3. Distribución de Decisiones del Motor de Fraude</h2>
    {{ svg_actions }}
  </section>

  <section class="section">
    <h2>4. Cumplimiento Detallado de SLOs por Canal</h2>
    <table>
      <thead>
        <tr>
          <th>Canal</th>
          <th class="num">Reqs</th>
          <th class="num">TPS</th>
          <th class="num">Err %</th>
          <th class="num">p50 (ms)</th>
          <th class="num">p95 (ms)</th>
          <th class="num">p99 (ms)</th>
          <th class="num">Motor p99</th>
          <th class="num">SLO p99</th>
          <th>Estado</th>
        </tr>
      </thead>
      <tbody>
        {% for ch in s.channels %}
        <tr>
          <td class="mono">{{ ch.channel }}</td>
          <td class="num">{{ "{:,}".format(ch.requests) }}</td>
          <td class="num">{{ "%.2f"|format(ch.rps) }}</td>
          <td class="num">{{ "%.3f"|format(ch.error_rate * 100) }}%</td>
          <td class="num">{{ "%.1f"|format(ch.p50_ms) }}</td>
          <td class="num">{{ "%.1f"|format(ch.p95_ms) }}</td>
          <td class="num"><strong>{{ "%.1f"|format(ch.p99_ms) }}</strong></td>
          <td class="num">{{ "%.1f"|format(ch.server_p99_ms) if ch.server_p99_ms else '—' }}</td>
          <td class="num">{{ "%.0f"|format(ch.slo_p99_ms) if ch.slo_p99_ms else '—' }}</td>
          <td class="{{ 'ok' if ch.passed else 'ko' }}">{{ 'PASS' if ch.passed else 'FAIL' }}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </section>

  {% if det %}
  <section class="section">
    <h2>5. Detección de Fraude: Matriz de Confusión y Cobertura</h2>
    {% if det.has_cm %}
    <div class="cm-grid">
      <div class="kpi"><div class="kpi-label">Verdaderos Positivos (TP)</div><div class="kpi-val ok">{{ det.cm.tp }}</div><div class="kpi-sub">Recall: {{ "%.2f"|format(det.recall_pct or 0) }}%</div></div>
      <div class="kpi"><div class="kpi-label">Falsos Negativos (FN)</div><div class="kpi-val {{ 'ko' if det.cm.fn > 0 else 'ok' }}">{{ det.cm.fn }}</div><div class="kpi-sub">F1 Score: {{ "%.2f"|format(det.f1_pct or 0) }}%</div></div>
      <div class="kpi"><div class="kpi-label">Verdaderos Negativos (TN)</div><div class="kpi-val ok">{{ det.cm.tn }}</div><div class="kpi-sub">Precision: {{ "%.2f"|format(det.precision_pct or 0) }}%</div></div>
      <div class="kpi"><div class="kpi-label">Falsos Positivos (FP)</div><div class="kpi-val {{ 'ko' if det.cm.fp > 0 else 'ok' }}">{{ det.cm.fp }}</div><div class="kpi-sub">FPR: {{ "%.2f"|format(det.fpr_pct) ~ '%' if det.fpr_pct is not none else 'N/A' }} · Rule Match: {{ "%.1f"|format(det.rule_match_rate_pct) ~ '%' if det.rule_match_rate_pct is not none else 'N/A' }}</div></div>
    </div>
    {% endif %}

    {% if det.by_difficulty %}
    <table style="margin-bottom:12px;">
      <thead>
        <tr>
          <th>Dificultad</th>
          <th class="num">TP / TN</th>
          <th class="num">FN / FP</th>
          <th class="num">Recall %</th>
          <th class="num">FPR %</th>
          <th>SLA</th>
        </tr>
      </thead>
      <tbody>
        {% for diff, d in det.by_difficulty.items() %}
        <tr>
          <td class="mono">{{ diff }}</td>
          <td class="num">{{ d.tp }} / {{ d.tn }}</td>
          <td class="num">{{ d.fn }} / {{ d.fp }}</td>
          <td class="num">{{ "%.2f"|format(d.recall_pct) }}%</td>
          <td class="num">{{ "%.2f"|format(d.fpr_pct) ~ '%' if d.fpr_pct is not none else '—' }}</td>
          <td class="{{ 'ok' if d.sla_passed is true else ('ko' if d.sla_passed is false and d.sla_enforced else 'warn') }}">
            {% if d.sla_passed is true %}PASS{% elif d.sla_passed is false %}{{ 'FAIL' if d.sla_enforced else 'INFO' }}{% else %}—{% endif %}
          </td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% endif %}

    {% if det.by_pattern %}
    <table style="margin-bottom:12px;">
      <thead>
        <tr>
          <th>Escenario</th>
          <th>Tipología</th>
          <th>Dificultad</th>
          <th>Canal</th>
          <th class="num">Detectados / Total</th>
          <th class="num">Recall / TNR</th>
          <th class="num">Rule Match</th>
          <th class="num">Paso Detección</th>
        </tr>
      </thead>
      <tbody>
        {% for pat, p in det.by_pattern.items() %}
        <tr>
          <td class="mono">{{ pat }}</td>
          <td class="mono">{{ p.typology | default('—') or '—' }}</td>
          <td class="mono">{{ p.difficulty | default('—') or '—' }}</td>
          <td class="mono">{{ p.channel | default('—') or '—' }}</td>
          <td class="num">{{ p.detected }} / {{ p.total }}</td>
          <td class="num {{ 'ok' if (p.recall_pct | default(0)) >= 75 else 'ko' }}">{{ "%.1f"|format(p.recall_pct | default(0)) }}%</td>
          <td class="num">{{ "%.1f"|format(p.rule_match_rate_pct) ~ '%' if p.rule_match_rate_pct is not none else '—' }}</td>
          <td class="num">{{ "%.1f"|format(p.avg_detected_at_step) if p.avg_detected_at_step is not none else '—' }}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% endif %}

    {% if det.cov_rows %}
    <h3 style="margin:12px 0 8px;font-size:12.5px;color:#334155;">Matriz de Cobertura (Canal × Tipología)</h3>
    <table>
      <thead>
        <tr>
          <th>Canal</th>
          {% for typ in det.cov_typologies %}
          <th style="text-align:center;">{{ typ }}</th>
          {% endfor %}
        </tr>
      </thead>
      <tbody>
        {% for row in det.cov_rows %}
        <tr>
          <td class="mono" style="font-weight:600;">{{ row.channel }}</td>
          {% for cell in row.cells %}
            {% if cell.empty %}
            <td class="cov-empty">—</td>
            {% else %}
            <td class="mono cov-{{ cell.status }}">{{ cell.label }}</td>
            {% endif %}
          {% endfor %}
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% endif %}
  </section>
  {% endif %}

  <section class="section">
    <h2>{{ '6' if det else '5' }}. Validadores de Correctitud y Detección</h2>
    <table>
      <thead><tr><th>Validador</th><th>Estado</th><th>Detalle</th></tr></thead>
      <tbody>
        {% for v in s.validators %}
        <tr>
          <td class="mono">{{ v.check }}</td>
          <td class="{{ 'ok' if v.passed else 'ko' }}">{{ 'PASS' if v.passed else 'FAIL' }}</td>
          <td class="mono" style="font-size:11px;color:#475569;">{{ v }}</td>
        </tr>
        {% else %}
        <tr><td colspan="3" style="color:#64748B;">Sin validadores registrados.</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </section>

  <section class="section">
    <h2>{{ '7' if det else '6' }}. Infraestructura: PostgreSQL, Colas pgmq y Sonda E2E</h2>
    <div class="infra-grid">
      <div class="kpi"><div class="kpi-label">PG Activas / Total</div><div class="kpi-val">{{ s.postgres_peaks.max_active_conns }} / {{ s.postgres_peaks.max_total_conns }}</div></div>
      <div class="kpi"><div class="kpi-label">PG En Espera</div><div class="kpi-val">{{ s.postgres_peaks.max_waiting_conns }}</div></div>
      <div class="kpi"><div class="kpi-label">Events / Decisions</div><div class="kpi-val">{{ s.postgres_peaks.final_events_mb }} / {{ s.postgres_peaks.final_decisions_mb }} MB</div></div>
      <div class="kpi"><div class="kpi-label">E2E Alerta p95</div><div class="kpi-val">{{ s.e2e_probe.p95_ms if s.e2e_probe.p95_ms is not none else 'N/A' }} ms</div></div>
    </div>
    {% if s.pgmq_peaks %}
    <table style="margin-top:12px;">
      <thead><tr><th>Cola pgmq</th><th class="num">Profundidad Máx.</th><th class="num">Edad Máx. Mensaje (s)</th></tr></thead>
      <tbody>
        {% for q, m in s.pgmq_peaks.items() %}
        <tr><td class="mono">{{ q }}</td><td class="num">{{ m.max_queue_length }}</td><td class="num">{{ m.max_oldest_age_sec }}</td></tr>
        {% endfor %}
      </tbody>
    </table>
    {% endif %}
  </section>

  <footer class="footer">
    <div>previtrace-stress-suite v0.1.0 · Shape: {{ s.scenario.shape }} · Nivel: {{ s.scenario.level }}</div>
    <div>Datos 100% sintéticos de prueba QA (BINs PCI seguros) · Uso interno de auditoría e ingeniería</div>
  </footer>
</div>
</body>
</html>
"""

_JINJA_ENV = Environment(autoescape=True)


def render_html_report(summary: dict[str, Any], output_path: Path) -> Path:
    """Render a standalone, offline-ready, A4/PDF-printable executive HTML report."""
    run_dir = output_path.parent
    ts_data = load_run_timeseries(run_dir, max_points=180) if run_dir.is_dir() else {}
    history = ts_data.get("history", []) if isinstance(ts_data, dict) else []
    peak_rps = float(ts_data.get("peak_rps", 0.0) or 0.0) if isinstance(ts_data, dict) else 0.0

    generated_utc = summary.get("finished_at") or datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    narrative = _build_executive_narrative(summary, peak_rps=peak_rps or None)
    det = _build_detection_context(summary)

    html = _JINJA_ENV.from_string(_HTML_TEMPLATE).render(
        s=summary,
        det=det,
        generated_utc=generated_utc,
        narrative=narrative,
        svg_timeseries=_svg_timeseries_chart(history),
        svg_channels=_svg_channel_bars(summary.get("channels", []) or []),
        svg_actions=_svg_action_distribution((summary.get("global_metrics") or {}).get("action_distribution", {})),
    )
    output_path.write_text(html, encoding="utf-8")
    return output_path
