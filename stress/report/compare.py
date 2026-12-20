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


def compare_runs(baseline_path: Path, candidate_path: Path) -> dict[str, Any]:
    base = _load_summary(baseline_path)
    cand = _load_summary(candidate_path)

    b_agg = base.get("aggregate", {})
    c_agg = cand.get("aggregate", {})

    base_ch = {c["channel"]: c for c in base.get("channels", [])}
    cand_ch = {c["channel"]: c for c in cand.get("channels", [])}
    all_names = sorted(set(base_ch) | set(cand_ch))

    channel_diffs = []
    for name in all_names:
        bc = base_ch.get(name, {})
        cc = cand_ch.get(name, {})
        b_p99 = float(bc.get("p99_ms", 0.0))
        c_p99 = float(cc.get("p99_ms", 0.0))
        delta_p99 = round(c_p99 - b_p99, 2)
        pct_p99 = round((delta_p99 / b_p99) * 100.0, 1) if b_p99 > 0 else 0.0
        channel_diffs.append(
            {
                "channel": name,
                "base_p99_ms": b_p99,
                "cand_p99_ms": c_p99,
                "delta_p99_ms": delta_p99,
                "delta_p99_pct": pct_p99,
                "base_rps": float(bc.get("rps", 0.0)),
                "cand_rps": float(cc.get("rps", 0.0)),
                "base_pass": bc.get("passed"),
                "cand_pass": cc.get("passed"),
            }
        )

    return {
        "baseline_run": base.get("run_id"),
        "candidate_run": cand.get("run_id"),
        "baseline_status": base.get("overall_status"),
        "candidate_status": cand.get("overall_status"),
        "aggregate_diff": {
            "base_rps": b_agg.get("rps", 0.0),
            "cand_rps": c_agg.get("rps", 0.0),
            "delta_rps": round(float(c_agg.get("rps", 0.0)) - float(b_agg.get("rps", 0.0)), 2),
            "base_p99_ms": b_agg.get("p99_ms", 0.0),
            "cand_p99_ms": c_agg.get("p99_ms", 0.0),
            "delta_p99_ms": round(float(c_agg.get("p99_ms", 0.0)) - float(b_agg.get("p99_ms", 0.0)), 2),
        },
        "channels": channel_diffs,
    }
