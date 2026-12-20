"""Time-series parser, downsampler, and mtime-based cache for stress test run CSV artifacts."""

from __future__ import annotations

import csv
import math
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

_CACHE_LOCK = threading.Lock()
_TIMESERIES_CACHE: dict[tuple[str, tuple[tuple[str, int], ...], int], dict[str, Any]] = {}
_CACHE_MAX_ENTRIES = 64

_TRACKED_FILES = (
    "locust_stats_history.csv",
    "server_metrics.csv",
    "pg_activity.csv",
    "pgmq_metrics.csv",
)


def _float(val: str | None, default: float = 0.0) -> float:
    if not val or val == "N/A":
        return default
    try:
        return float(val)
    except ValueError:
        return default


def _int(val: str | None, default: int = 0) -> int:
    if not val or val == "N/A":
        return default
    try:
        return int(float(val))
    except ValueError:
        return default


def _downsample_list(items: list[dict[str, Any]], max_points: int) -> list[dict[str, Any]]:
    """Uniformly downsample a sorted list while preserving first and last points."""
    n = len(items)
    if n <= max_points or max_points < 2:
        return items
    step = (n - 1) / (max_points - 1)
    indices = [round(i * step) for i in range(max_points)]
    return [items[idx] for idx in indices]


def _mtime_signature(run_dir: Path) -> tuple[tuple[str, int], ...]:
    sig: list[tuple[str, int]] = []
    for fname in _TRACKED_FILES:
        p = run_dir / fname
        if p.is_file():
            st = p.stat()
            sig.append((fname, st.st_mtime_ns))
    return tuple(sig)


def _parse_locust_history(path: Path, max_points: int) -> tuple[list[dict[str, Any]], float, float]:
    """Parse Aggregated rows from locust_stats_history.csv -> (series, peak_rps, duration_sec)."""
    if not path.is_file():
        return [], 0.0, 0.0

    rows: list[dict[str, Any]] = []
    t0: float | None = None
    t_last: float = 0.0
    peak_rps = 0.0

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for r in reader:
            if r.get("Name") != "Aggregated":
                continue
            ts = _float(r.get("Timestamp"))
            if ts <= 0:
                continue
            if t0 is None:
                t0 = ts
            t_last = ts
            rps = _float(r.get("Requests/s"))
            if rps > peak_rps:
                peak_rps = rps
            rows.append(
                {
                    "ts": int(ts),
                    "elapsed_s": round(ts - t0, 1),
                    "users": _int(r.get("User Count")),
                    "rps": round(rps, 2),
                    "failures_s": round(_float(r.get("Failures/s")), 3),
                    "p50_ms": round(_float(r.get("50%")), 1),
                    "p95_ms": round(_float(r.get("95%")), 1),
                    "p99_ms": round(_float(r.get("99%")), 1),
                    "total_requests": _int(r.get("Total Request Count")),
                    "total_failures": _int(r.get("Total Failure Count")),
                }
            )

    duration = round(max(0.0, t_last - (t0 or t_last)), 1)
    return _downsample_list(rows, max_points), round(peak_rps, 2), duration


def _parse_server_metrics_buckets(
    path: Path,
    max_points: int,
    base_ts: float | None = None,
) -> list[dict[str, Any]]:
    """Aggregate server_metrics.csv into time buckets (5-10s adaptive, <= max_points)."""
    if not path.is_file():
        return []

    raw_rows: list[tuple[float, float, float, int, int]] = []
    min_ts = math.inf
    max_ts = 0.0

    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header:
            return []
        col_idx = {name.strip(): idx for idx, name in enumerate(header)}
        i_ts = col_idx.get("ts")
        i_slat = col_idx.get("server_latency_ms")
        i_clat = col_idx.get("client_latency_ms")
        i_deg = col_idx.get("degraded_mode")
        i_code = col_idx.get("status_code")
        if i_ts is None:
            return []

        for row in reader:
            if len(row) <= i_ts:
                continue
            ts = _float(row[i_ts])
            if ts <= 0:
                continue
            if ts < min_ts:
                min_ts = ts
            if ts > max_ts:
                max_ts = ts
            slat = _float(row[i_slat]) if i_slat is not None and len(row) > i_slat else 0.0
            clat = _float(row[i_clat]) if i_clat is not None and len(row) > i_clat else 0.0
            deg = _int(row[i_deg]) if i_deg is not None and len(row) > i_deg else 0
            code = _int(row[i_code]) if i_code is not None and len(row) > i_code else 200
            raw_rows.append((ts, slat, clat, deg, code))

    if not raw_rows or not math.isfinite(min_ts):
        return []

    t0 = base_ts if (base_ts is not None and base_ts > 0) else min_ts
    span = max(1.0, max_ts - min_ts)
    bucket_sec = max(5.0, math.ceil(span / max(1, max_points)))
    if span <= 120:
        bucket_sec = 5.0
    elif span <= 600:
        bucket_sec = max(5.0, math.ceil(span / min(max_points, 120)))

    buckets: dict[int, dict[str, Any]] = {}
    for ts, slat, clat, deg, code in raw_rows:
        b_idx = int((ts - t0) // bucket_sec)
        b = buckets.get(b_idx)
        if b is None:
            b = {
                "ts": round(t0 + b_idx * bucket_sec, 1),
                "elapsed_s": round(max(0.0, b_idx * bucket_sec), 1),
                "slats": [],
                "clats": [],
                "count": 0,
                "degraded": 0,
                "http_5xx": 0,
                "http_429": 0,
            }
            buckets[b_idx] = b
        b["count"] += 1
        if slat > 0:
            b["slats"].append(slat)
        if clat > 0:
            b["clats"].append(clat)
        if deg == 1:
            b["degraded"] += 1
        if code == 429:
            b["http_429"] += 1
        elif code >= 500:
            b["http_5xx"] += 1

    series: list[dict[str, Any]] = []
    for b_idx in sorted(buckets):
        b = buckets[b_idx]
        slats = b["slats"]
        clats = b["clats"]
        if slats:
            s50, s95, s99 = np.percentile(slats, [50, 95, 99])
        else:
            s50 = s95 = s99 = 0.0
        if clats:
            c50, c95, c99 = np.percentile(clats, [50, 95, 99])
        else:
            c50 = c95 = c99 = 0.0

        series.append(
            {
                "ts": int(b["ts"]),
                "elapsed_s": b["elapsed_s"],
                "count": b["count"],
                "server_p50_ms": round(float(s50), 2),
                "server_p95_ms": round(float(s95), 2),
                "server_p99_ms": round(float(s99), 2),
                "client_p50_ms": round(float(c50), 2),
                "client_p95_ms": round(float(c95), 2),
                "client_p99_ms": round(float(c99), 2),
                "http_5xx": b["http_5xx"],
                "http_429": b["http_429"],
                "degraded_count": b["degraded"],
            }
        )

    return _downsample_list(series, max_points)


def _parse_pg_activity(path: Path, max_points: int, base_ts: float | None = None) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    t0 = base_ts
    with path.open("r", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            ts = _float(r.get("ts"))
            if ts <= 0:
                continue
            if t0 is None:
                t0 = ts
            rows.append(
                {
                    "ts": int(ts),
                    "elapsed_s": round(max(0.0, ts - t0), 1),
                    "active": _int(r.get("active")),
                    "idle": _int(r.get("idle")),
                    "idle_in_tx": _int(r.get("idle_in_tx")),
                    "waiting": _int(r.get("waiting")),
                    "total": _int(r.get("total")),
                    "events_mb": round(_float(r.get("events_mb")), 2),
                    "decisions_mb": round(_float(r.get("decisions_mb")), 2),
                }
            )
    return _downsample_list(rows, max_points)


def _parse_pgmq_metrics(
    path: Path,
    max_points: int,
    base_ts: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    if not path.is_file():
        return {}
    by_queue: dict[str, list[dict[str, Any]]] = defaultdict(list)
    t0 = base_ts
    with path.open("r", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            ts = _float(r.get("ts"))
            q = (r.get("queue_name") or "").strip()
            if ts <= 0 or not q:
                continue
            if t0 is None:
                t0 = ts
            by_queue[q].append(
                {
                    "ts": int(ts),
                    "elapsed_s": round(max(0.0, ts - t0), 1),
                    "queue_length": _int(r.get("queue_length")),
                    "oldest_msg_age_sec": _int(r.get("oldest_msg_age_sec")),
                    "total_messages": _int(r.get("total_messages")),
                }
            )
    return {q: _downsample_list(pts, max_points) for q, pts in sorted(by_queue.items())}


def _build_capacity_curve(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build TPS vs latency percentiles points sorted by TPS for S05/S06 capacity visualization."""
    valid = [p for p in history if p["rps"] > 0 and p["p99_ms"] > 0]
    if not valid:
        return []
    ordered = sorted(valid, key=lambda p: p["rps"])
    return _downsample_list(
        [
            {
                "rps": p["rps"],
                "users": p["users"],
                "p50_ms": p["p50_ms"],
                "p95_ms": p["p95_ms"],
                "p99_ms": p["p99_ms"],
                "failures_s": p["failures_s"],
            }
            for p in ordered
        ],
        max_points=80,
    )


def load_run_timeseries(run_dir: Path, max_points: int = 240) -> dict[str, Any]:
    """Load and downsample all time-series CSVs for a run directory with mtime caching."""
    resolved = run_dir.resolve()
    sig = _mtime_signature(resolved)
    cache_key = (str(resolved), sig, max_points)

    with _CACHE_LOCK:
        cached = _TIMESERIES_CACHE.get(cache_key)
        if cached is not None:
            return cached

    history, peak_rps, duration_sec = _parse_locust_history(resolved / "locust_stats_history.csv", max_points)
    base_ts = float(history[0]["ts"]) if history else None
    server_latency = _parse_server_metrics_buckets(resolved / "server_metrics.csv", max_points, base_ts=base_ts)
    pg_activity = _parse_pg_activity(resolved / "pg_activity.csv", max_points, base_ts=base_ts)
    pgmq = _parse_pgmq_metrics(resolved / "pgmq_metrics.csv", max_points, base_ts=base_ts)
    capacity_curve = _build_capacity_curve(history)

    payload: dict[str, Any] = {
        "run_id": resolved.name,
        "peak_rps": peak_rps,
        "duration_sec": duration_sec,
        "history": history,
        "server_latency": server_latency,
        "pg_activity": pg_activity,
        "pgmq": pgmq,
        "capacity_curve": capacity_curve,
        "available_series": {
            "history": bool(history),
            "server_latency": bool(server_latency),
            "pg_activity": bool(pg_activity),
            "pgmq": bool(pgmq),
            "capacity_curve": bool(capacity_curve),
        },
    }

    with _CACHE_LOCK:
        if len(_TIMESERIES_CACHE) >= _CACHE_MAX_ENTRIES:
            _TIMESERIES_CACHE.pop(next(iter(_TIMESERIES_CACHE)))
        _TIMESERIES_CACHE[cache_key] = payload

    return payload


def parse_run_failures(run_dir: Path, limit: int = 200) -> dict[str, Any]:
    """Parse locust_failures.csv and locust_exceptions.csv with a safe row limit."""
    failures: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []

    fail_file = run_dir / "locust_failures.csv"
    if fail_file.is_file():
        with fail_file.open("r", encoding="utf-8", newline="") as fh:
            for idx, r in enumerate(csv.DictReader(fh)):
                if idx >= limit:
                    break
                failures.append(
                    {
                        "method": r.get("Method", ""),
                        "name": r.get("Name", ""),
                        "error": r.get("Error", ""),
                        "occurrences": _int(r.get("Occurrences")),
                        "first_seen": r.get("First Seen", ""),
                        "last_seen": r.get("Last Seen", ""),
                    }
                )

    exc_file = run_dir / "locust_exceptions.csv"
    if exc_file.is_file():
        with exc_file.open("r", encoding="utf-8", newline="") as fh:
            for idx, r in enumerate(csv.DictReader(fh)):
                if idx >= limit:
                    break
                exceptions.append(
                    {
                        "count": _int(r.get("Count")),
                        "message": r.get("Message", ""),
                        "traceback": (r.get("Traceback", "") or "")[:2000],
                        "nodes": r.get("Nodes", ""),
                    }
                )

    return {
        "run_id": run_dir.name,
        "failures": failures,
        "exceptions": exceptions,
        "total_failures_types": len(failures),
        "total_exceptions_types": len(exceptions),
    }


def clear_timeseries_cache() -> None:
    """Clear the in-memory timeseries cache (primarily for tests or post-delete cleanup)."""
    with _CACHE_LOCK:
        _TIMESERIES_CACHE.clear()
