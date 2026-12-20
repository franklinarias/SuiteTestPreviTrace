"""Regression comparator between two stress test run summaries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _load_summary(path_or_dir: Path) -> dict[str, Any]:
    target = path_or_dir / "summary.json" if path_or_dir.is_dir() else path_or_dir
    if not target.is_file():
        raise FileNotFoundError(f"summary.json not found at {target}")
    return json.loads(target.read_text(encoding="utf-8"))


def _pct(delta: float, base: float) -> float:
    return round((delta / base) * 100.0, 1) if base > 0 else 0.0


def _weighted_server_p99(channels: list[dict[str, Any]]) -> float:
    weighted = 0.0
    total_reqs = 0
    for ch in channels:
        sp99 = float(ch.get("server_p99_ms", 0.0) or 0.0)
        reqs = int(ch.get("requests", 0) or 0)
        if sp99 > 0 and reqs > 0:
            weighted += sp99 * reqs
            total_reqs += reqs
    return round(weighted / total_reqs, 2) if total_reqs > 0 else 0.0


def _diff_validators(base_vals: list[dict[str, Any]], cand_vals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    b_map = {str(v.get("check", f"check_{i}")): v for i, v in enumerate(base_vals)}
    c_map = {str(v.get("check", f"check_{i}")): v for i, v in enumerate(cand_vals)}
    out: list[dict[str, Any]] = []
    for name in sorted(set(b_map) | set(c_map)):
        bv = b_map.get(name)
        cv = c_map.get(name)
        b_pass = bv.get("passed") if bv is not None else None
        c_pass = cv.get("passed") if cv is not None else None
        if b_pass is True and c_pass is False:
            change = "PASS->FAIL"
        elif b_pass is False and c_pass is True:
            change = "FAIL->PASS"
        elif b_pass is None and c_pass is not None:
            change = "ADDED"
        elif b_pass is not None and c_pass is None:
            change = "REMOVED"
        else:
            change = "UNCHANGED"
        out.append(
            {
                "check": name,
                "base_passed": b_pass,
                "cand_passed": c_pass,
                "status_change": change,
                "base_detail": bv,
                "cand_detail": cv,
            }
        )
    return out


def _diff_actions(base_actions: dict[str, Any], cand_actions: dict[str, Any]) -> list[dict[str, Any]]:
    all_keys = sorted(set(base_actions) | set(cand_actions))
    out: list[dict[str, Any]] = []
    for k in all_keys:
        b_cnt = int(base_actions.get(k, 0) or 0)
        c_cnt = int(cand_actions.get(k, 0) or 0)
        out.append({"action": k, "base_count": b_cnt, "cand_count": c_cnt, "delta": c_cnt - b_cnt})
    return out


def compare_runs(
    baseline_path: Path,
    candidate_path: Path,
    *,
    p99_regression_pct: float = 10.0,
) -> dict[str, Any]:
    """Compare baseline and candidate summaries with full latency/error/validator deltas and verdict."""
    base = _load_summary(baseline_path)
    cand = _load_summary(candidate_path)

    b_agg = base.get("aggregate", {}) or {}
    c_agg = cand.get("aggregate", {}) or {}
    b_gm = base.get("global_metrics", {}) or {}
    c_gm = cand.get("global_metrics", {}) or {}
    b_channels = base.get("channels", []) or []
    c_channels = cand.get("channels", []) or []

    b_rps = float(b_agg.get("rps", 0.0) or 0.0)
    c_rps = float(c_agg.get("rps", 0.0) or 0.0)
    d_rps = round(c_rps - b_rps, 2)

    b_p50 = float(b_agg.get("p50_ms", 0.0) or 0.0)
    c_p50 = float(c_agg.get("p50_ms", 0.0) or 0.0)
    d_p50 = round(c_p50 - b_p50, 2)

    b_p95 = float(b_agg.get("p95_ms", 0.0) or 0.0)
    c_p95 = float(c_agg.get("p95_ms", 0.0) or 0.0)
    d_p95 = round(c_p95 - b_p95, 2)

    b_p99 = float(b_agg.get("p99_ms", 0.0) or 0.0)
    c_p99 = float(c_agg.get("p99_ms", 0.0) or 0.0)
    d_p99 = round(c_p99 - b_p99, 2)

    b_srv_p99 = _weighted_server_p99(b_channels)
    c_srv_p99 = _weighted_server_p99(c_channels)
    d_srv_p99 = round(c_srv_p99 - b_srv_p99, 2)

    b_reqs = int(b_agg.get("requests", 0) or 0)
    c_reqs = int(c_agg.get("requests", 0) or 0)
    b_fails = int(b_agg.get("failures", 0) or 0)
    c_fails = int(c_agg.get("failures", 0) or 0)
    b_err = round((b_fails / b_reqs) if b_reqs > 0 else 0.0, 5)
    c_err = round((c_fails / c_reqs) if c_reqs > 0 else 0.0, 5)

    b_5xx = int(b_gm.get("http_5xx_count", 0) or 0)
    c_5xx = int(c_gm.get("http_5xx_count", 0) or 0)
    b_429 = int(b_gm.get("http_429_count", 0) or 0)
    c_429 = int(c_gm.get("http_429_count", 0) or 0)
    b_deg = float(b_gm.get("degraded_ratio", 0.0) or 0.0)
    c_deg = float(c_gm.get("degraded_ratio", 0.0) or 0.0)

    base_ch = {c["channel"]: c for c in b_channels}
    cand_ch = {c["channel"]: c for c in c_channels}
    all_names = sorted(set(base_ch) | set(cand_ch))

    channel_diffs: list[dict[str, Any]] = []
    channels_regressed: list[str] = []
    channels_improved: list[str] = []

    for name in all_names:
        bc = base_ch.get(name, {})
        cc = cand_ch.get(name, {})
        ch_b_p50 = float(bc.get("p50_ms", 0.0) or 0.0)
        ch_c_p50 = float(cc.get("p50_ms", 0.0) or 0.0)
        ch_b_p95 = float(bc.get("p95_ms", 0.0) or 0.0)
        ch_c_p95 = float(cc.get("p95_ms", 0.0) or 0.0)
        ch_b_p99 = float(bc.get("p99_ms", 0.0) or 0.0)
        ch_c_p99 = float(cc.get("p99_ms", 0.0) or 0.0)
        ch_d_p99 = round(ch_c_p99 - ch_b_p99, 2)
        ch_pct_p99 = _pct(ch_d_p99, ch_b_p99)

        ch_b_sp99 = float(bc.get("server_p99_ms", 0.0) or 0.0)
        ch_c_sp99 = float(cc.get("server_p99_ms", 0.0) or 0.0)
        ch_b_err = float(bc.get("error_rate", 0.0) or 0.0)
        ch_c_err = float(cc.get("error_rate", 0.0) or 0.0)

        b_pass = bc.get("passed")
        c_pass = cc.get("passed")
        if b_pass is True and c_pass is False:
            status_change = "PASS->FAIL"
            channels_regressed.append(name)
        elif b_pass is False and c_pass is True:
            status_change = "FAIL->PASS"
            channels_improved.append(name)
        else:
            status_change = "UNCHANGED"

        channel_diffs.append(
            {
                "channel": name,
                "base_p50_ms": ch_b_p50,
                "cand_p50_ms": ch_c_p50,
                "delta_p50_ms": round(ch_c_p50 - ch_b_p50, 2),
                "base_p95_ms": ch_b_p95,
                "cand_p95_ms": ch_c_p95,
                "delta_p95_ms": round(ch_c_p95 - ch_b_p95, 2),
                "base_p99_ms": ch_b_p99,
                "cand_p99_ms": ch_c_p99,
                "delta_p99_ms": ch_d_p99,
                "delta_p99_pct": ch_pct_p99,
                "base_server_p99_ms": ch_b_sp99,
                "cand_server_p99_ms": ch_c_sp99,
                "delta_server_p99_ms": round(ch_c_sp99 - ch_b_sp99, 2),
                "base_rps": float(bc.get("rps", 0.0) or 0.0),
                "cand_rps": float(cc.get("rps", 0.0) or 0.0),
                "delta_rps": round(float(cc.get("rps", 0.0) or 0.0) - float(bc.get("rps", 0.0) or 0.0), 2),
                "base_error_rate": ch_b_err,
                "cand_error_rate": ch_c_err,
                "delta_error_rate": round(ch_c_err - ch_b_err, 5),
                "base_pass": b_pass,
                "cand_pass": c_pass,
                "status_change": status_change,
            }
        )

    validators_diff = _diff_validators(base.get("validators", []) or [], cand.get("validators", []) or [])
    action_diff = _diff_actions(
        b_gm.get("action_distribution", {}) or {},
        c_gm.get("action_distribution", {}) or {},
    )

    # Determine executive verdict
    regression_reasons: list[str] = []
    improvement_reasons: list[str] = []

    b_status = base.get("overall_status")
    c_status = cand.get("overall_status")
    if b_status == "PASS" and c_status == "FAIL":
        regression_reasons.append("Estado global pasó de PASS a FAIL.")
    elif b_status == "FAIL" and c_status == "PASS":
        improvement_reasons.append("Estado global mejoró de FAIL a PASS.")

    if channels_regressed:
        regression_reasons.append(f"Canales en regresión SLO (PASS->FAIL): {', '.join(channels_regressed)}.")
    if channels_improved:
        improvement_reasons.append(f"Canales recuperados en SLO (FAIL->PASS): {', '.join(channels_improved)}.")

    if c_5xx > b_5xx:
        regression_reasons.append(f"Incremento de errores HTTP 5xx (+{c_5xx - b_5xx}).")
    elif c_5xx < b_5xx:
        improvement_reasons.append(f"Reducción de errores HTTP 5xx ({c_5xx - b_5xx}).")

    d_p99_pct = _pct(d_p99, b_p99)
    d_rps_pct = _pct(d_rps, b_rps)
    if d_p99_pct > p99_regression_pct and d_p99 > 5.0:
        regression_reasons.append(f"Latencia global p99 empeoró +{d_p99_pct:.1f}% (+{d_p99:.1f} ms).")
    elif d_p99_pct <= -p99_regression_pct and d_p99 <= -5.0:
        improvement_reasons.append(f"Latencia global p99 mejoró {d_p99_pct:.1f}% ({d_p99:.1f} ms).")

    if d_rps_pct >= 5.0 and d_p99_pct <= p99_regression_pct:
        improvement_reasons.append(f"Throughput global aumentó +{d_rps_pct:.1f}% (+{d_rps:.2f} TPS).")

    regressed_vals = [v["check"] for v in validators_diff if v["status_change"] == "PASS->FAIL"]
    if regressed_vals:
        regression_reasons.append(f"Validadores fallaron: {', '.join(regressed_vals)}.")

    if regression_reasons:
        verdict = "REGRESSED"
        verdict_reasons = regression_reasons
    elif improvement_reasons:
        verdict = "IMPROVED"
        verdict_reasons = improvement_reasons
    else:
        verdict = "NEUTRAL"
        verdict_reasons = ["Sin cambios significativos fuera de los umbrales de tolerancia."]

    return {
        "baseline_run": base.get("run_id"),
        "candidate_run": cand.get("run_id"),
        "baseline_tag": base.get("tag", ""),
        "candidate_tag": cand.get("tag", ""),
        "baseline_status": b_status,
        "candidate_status": c_status,
        "verdict": verdict,
        "verdict_reasons": verdict_reasons,
        "aggregate_diff": {
            "base_rps": b_rps,
            "cand_rps": c_rps,
            "delta_rps": d_rps,
            "delta_rps_pct": d_rps_pct,
            "base_p50_ms": b_p50,
            "cand_p50_ms": c_p50,
            "delta_p50_ms": d_p50,
            "delta_p50_pct": _pct(d_p50, b_p50),
            "base_p95_ms": b_p95,
            "cand_p95_ms": c_p95,
            "delta_p95_ms": d_p95,
            "delta_p95_pct": _pct(d_p95, b_p95),
            "base_p99_ms": b_p99,
            "cand_p99_ms": c_p99,
            "delta_p99_ms": d_p99,
            "delta_p99_pct": d_p99_pct,
            "base_server_p99_ms": b_srv_p99,
            "cand_server_p99_ms": c_srv_p99,
            "delta_server_p99_ms": d_srv_p99,
            "delta_server_p99_pct": _pct(d_srv_p99, b_srv_p99),
            "base_requests": b_reqs,
            "cand_requests": c_reqs,
            "base_failures": b_fails,
            "cand_failures": c_fails,
            "base_error_rate": b_err,
            "cand_error_rate": c_err,
            "delta_error_rate": round(c_err - b_err, 5),
            "base_http_5xx": b_5xx,
            "cand_http_5xx": c_5xx,
            "delta_http_5xx": c_5xx - b_5xx,
            "base_http_429": b_429,
            "cand_http_429": c_429,
            "delta_http_429": c_429 - b_429,
            "base_degraded_ratio": round(b_deg, 5),
            "cand_degraded_ratio": round(c_deg, 5),
            "delta_degraded_ratio": round(c_deg - b_deg, 5),
        },
        "channels": channel_diffs,
        "validators_diff": validators_diff,
        "action_distribution_diff": action_diff,
    }
