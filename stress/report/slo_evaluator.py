"""Evaluates Locust CSVs, server metrics, pgmq lag, and validators against PreviTrace SLOs."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from stress.settings import RuntimePlan


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _float(val: str | None, default: float = 0.0) -> float:
    try:
        return float(val) if val not in (None, "", "N/A") else default
    except ValueError:
        return default


def _int(val: str | None, default: int = 0) -> int:
    try:
        return int(float(val)) if val not in (None, "", "N/A") else default
    except ValueError:
        return default


def evaluate_run(
    *,
    plan: RuntimePlan,
    results_dir: Path,
    validators: list[dict[str, Any]],
    sut_info: dict[str, Any] | None = None,
    chaos_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build summary.json evaluating all channels against plan.slo."""
    stats_rows = _read_csv_rows(results_dir / "locust_stats.csv")
    server_rows = _read_csv_rows(results_dir / "server_metrics.csv")
    pgmq_rows = _read_csv_rows(results_dir / "pgmq_metrics.csv")
    pg_act_rows = _read_csv_rows(results_dir / "pg_activity.csv")
    e2e_rows = _read_csv_rows(results_dir / "e2e_probe.csv")

    # Group server_metrics by channel
    server_lat_by_ch: dict[str, list[float]] = defaultdict(list)
    degraded_count = 0
    total_server_rows = 0
    http_5xx = 0
    http_429 = 0
    action_counts: dict[str, int] = defaultdict(int)
    for r in server_rows:
        total_server_rows += 1
        ch = r.get("channel", "")
        slat = _float(r.get("server_latency_ms"))
        if slat > 0:
            server_lat_by_ch[ch].append(slat)
        if _int(r.get("degraded_mode")) == 1:
            degraded_count += 1
        code = _int(r.get("status_code"))
        if code == 429:
            http_429 += 1
        elif code >= 500:
            http_5xx += 1
        action_counts[r.get("action", "UNKNOWN")] += 1

    channel_results: list[dict[str, Any]] = []
    agg_row: dict[str, Any] = {}
    all_channels_pass = True

    for row in stats_rows:
        name = row.get("Name", "")
        if name == "Aggregated":
            agg_row = {
                "requests": _int(row.get("Request Count")),
                "failures": _int(row.get("Failure Count")),
                "rps": round(_float(row.get("Requests/s")), 2),
                "p50_ms": round(_float(row.get("50%")), 2),
                "p95_ms": round(_float(row.get("95%")), 2),
                "p99_ms": round(_float(row.get("99%")), 2),
                "max_ms": round(_float(row.get("Max Response Time")), 2),
            }
            continue

        req_count = _int(row.get("Request Count"))
        fail_count = _int(row.get("Failure Count"))
        err_rate = (fail_count / req_count) if req_count > 0 else 0.0
        p50 = _float(row.get("50%"))
        p95 = _float(row.get("95%"))
        p99 = _float(row.get("99%"))
        rps = _float(row.get("Requests/s"))

        srv_vals = server_lat_by_ch.get(name, [])
        srv_p95 = float(np.percentile(srv_vals, 95)) if srv_vals else 0.0
        srv_p99 = float(np.percentile(srv_vals, 99)) if srv_vals else 0.0

        slo = plan.slo.channels.get(name)
        if slo is not None:
            p95_ok = p95 <= slo.p95_ms
            p99_ok = p99 <= slo.p99_ms
            err_ok = err_rate <= slo.max_error_rate
            passed = p95_ok and p99_ok and err_ok
            if not passed:
                all_channels_pass = False
        else:
            p95_ok = p99_ok = err_ok = passed = True

        channel_results.append(
            {
                "channel": name,
                "requests": req_count,
                "failures": fail_count,
                "error_rate": round(err_rate, 5),
                "rps": round(rps, 2),
                "p50_ms": round(p50, 2),
                "p95_ms": round(p95, 2),
                "p99_ms": round(p99, 2),
                "server_p95_ms": round(srv_p95, 2),
                "server_p99_ms": round(srv_p99, 2),
                "slo_p95_ms": slo.p95_ms if slo else None,
                "slo_p99_ms": slo.p99_ms if slo else None,
                "slo_max_error_rate": slo.max_error_rate if slo else None,
                "passed": passed,
            }
        )

    # E2E alert probe summary
    e2e_latencies = [_float(r.get("alert_e2e_ms")) for r in e2e_rows if _int(r.get("alert_created")) == 1]
    e2e_summary = {
        "probes_sent": len(e2e_rows),
        "alerts_observed": len(e2e_latencies),
        "p50_ms": round(float(np.percentile(e2e_latencies, 50)), 1) if e2e_latencies else None,
        "p95_ms": round(float(np.percentile(e2e_latencies, 95)), 1) if e2e_latencies else None,
        "p99_ms": round(float(np.percentile(e2e_latencies, 99)), 1) if e2e_latencies else None,
    }

    # PGMQ peak depth & age
    pgmq_peaks: dict[str, dict[str, int]] = {}
    for r in pgmq_rows:
        q = r.get("queue_name", "")
        qlen = _int(r.get("queue_length"))
        age = _int(r.get("oldest_msg_age_sec"))
        cur = pgmq_peaks.setdefault(q, {"max_queue_length": 0, "max_oldest_age_sec": 0})
        cur["max_queue_length"] = max(cur["max_queue_length"], qlen)
        cur["max_oldest_age_sec"] = max(cur["max_oldest_age_sec"], age)

    # Postgres activity peak
    pg_summary = {
        "max_active_conns": max((_int(r.get("active")) for r in pg_act_rows), default=0),
        "max_total_conns": max((_int(r.get("total")) for r in pg_act_rows), default=0),
        "max_waiting_conns": max((_int(r.get("waiting")) for r in pg_act_rows), default=0),
        "final_events_mb": _float(pg_act_rows[-1].get("events_mb")) if pg_act_rows else 0.0,
        "final_decisions_mb": _float(pg_act_rows[-1].get("decisions_mb")) if pg_act_rows else 0.0,
    }

    degraded_ratio = (degraded_count / total_server_rows) if total_server_rows > 0 else 0.0
    validators_pass = all(v.get("passed", True) for v in validators)
    global_checks_pass = (
        http_5xx <= plan.slo.max_5xx_count
        and degraded_ratio <= plan.slo.max_degraded_ratio
        and validators_pass
    )
    overall_pass = all_channels_pass and global_checks_pass and agg_row.get("requests", 0) > 0

    # Derive timing metadata from locust_stats_history.csv or server_metrics.csv (additive fields)
    hist_rows = _read_csv_rows(results_dir / "locust_stats_history.csv")
    timestamps = [_float(r.get("Timestamp")) for r in hist_rows if _float(r.get("Timestamp")) > 0]
    if not timestamps:
        timestamps = [_float(r.get("ts")) for r in server_rows if _float(r.get("ts")) > 0]
    if timestamps:
        t_start = min(timestamps)
        t_end = max(timestamps)
        duration_sec = round(max(0.0, t_end - t_start), 1)
        started_at = datetime.fromtimestamp(t_start, tz=UTC).isoformat()
        finished_at = datetime.fromtimestamp(t_end, tz=UTC).isoformat()
    else:
        now_iso = datetime.now(tz=UTC).isoformat()
        duration_sec = 0.0
        started_at = now_iso
        finished_at = now_iso

    summary: dict[str, Any] = {
        "run_id": plan.run_id,
        "tag": plan.tag,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_sec": duration_sec,
        "scenario": {
            "id": plan.scenario.id,
            "key": plan.scenario.key,
            "name": plan.scenario.name,
            "mix": plan.mix.name,
            "shape": plan.scenario.shape,
            "level": plan.level.name,
            "target_tps": plan.target_tps_override or plan.level.target_tps,
        },
        "sut": sut_info or {"target_url": plan.env.target_url},
        "overall_status": "PASS" if overall_pass else "FAIL",
        "overall_passed": overall_pass,
        "aggregate": agg_row,
        "global_metrics": {
            "http_5xx_count": http_5xx,
            "http_429_count": http_429,
            "degraded_count": degraded_count,
            "degraded_ratio": round(degraded_ratio, 5),
            "action_distribution": dict(action_counts),
        },
        "channels": channel_results,
        "e2e_probe": e2e_summary,
        "pgmq_peaks": pgmq_peaks,
        "postgres_peaks": pg_summary,
        "validators": validators,
        "chaos_events": chaos_events or [],
    }

    (results_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
