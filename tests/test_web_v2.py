"""Tests for Phase 1 & Phase 2: API v2, timeseries, comparator v2, security, and static assets."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from stress.report.compare import compare_runs
from stress.report.timeseries import clear_timeseries_cache, load_run_timeseries, parse_run_failures
from stress.web import create_web_app
from stress.web.security import CSP_POLICY


def _make_sample_run(
    base_dir: Path,
    run_id: str,
    *,
    rps: float = 25.0,
    p50: float = 20.0,
    p95: float = 55.0,
    p99: float = 80.0,
    server_p99: float = 12.0,
    http_5xx: int = 0,
    passed: bool = True,
    with_failures: bool = False,
) -> Path:
    run_dir = base_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "run_id": run_id,
        "tag": "qa-test",
        "started_at": "2026-12-20T12:00:00+00:00",
        "finished_at": "2026-12-20T12:02:00+00:00",
        "duration_sec": 120.0,
        "scenario": {
            "id": "S04",
            "key": "S04_target_peak",
            "name": "Target Peak 30 TPS",
            "mix": "retail_normal",
            "shape": "load",
            "level": "L3",
            "target_tps": 30.0,
        },
        "sut": {"target_url": "http://127.0.0.1:8000"},
        "overall_status": "PASS" if passed else "FAIL",
        "overall_passed": passed,
        "aggregate": {
            "requests": 3000,
            "failures": http_5xx,
            "rps": rps,
            "p50_ms": p50,
            "p95_ms": p95,
            "p99_ms": p99,
            "max_ms": p99 * 1.4,
        },
        "global_metrics": {
            "http_5xx_count": http_5xx,
            "http_429_count": 0,
            "degraded_count": 0,
            "degraded_ratio": 0.0,
            "action_distribution": {"APPROVE": 2800, "REVIEW": 150, "BLOCK": 50},
        },
        "channels": [
            {
                "channel": "evaluate[pos]",
                "requests": 1500,
                "failures": http_5xx,
                "error_rate": round(http_5xx / 1500, 5),
                "rps": round(rps * 0.5, 2),
                "p50_ms": p50,
                "p95_ms": p95,
                "p99_ms": p99,
                "server_p95_ms": round(server_p99 * 0.8, 2),
                "server_p99_ms": server_p99,
                "slo_p95_ms": 60.0,
                "slo_p99_ms": 100.0,
                "slo_max_error_rate": 0.005,
                "passed": passed,
            }
        ],
        "e2e_probe": {"probes_sent": 0, "alerts_observed": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None},
        "pgmq_peaks": {},
        "postgres_peaks": {
            "max_active_conns": 0,
            "max_total_conns": 0,
            "max_waiting_conns": 0,
            "final_events_mb": 0.0,
            "final_decisions_mb": 0.0,
        },
        "validators": [
            {"check": "idempotency", "passed": True, "sampled_replays": 10, "replays_matched": 10},
            {"check": "detection", "passed": True, "overall_recall_pct": 92.5},
        ],
        "chaos_events": [],
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (run_dir / "plan.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    (run_dir / "report.html").write_text("<html><body>OK</body></html>", encoding="utf-8")

    # locust_stats_history.csv with 300 rows to test downsampling
    with (run_dir / "locust_stats_history.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "Timestamp",
                "User Count",
                "Type",
                "Name",
                "Requests/s",
                "Failures/s",
                "50%",
                "95%",
                "99%",
                "Total Request Count",
                "Total Failure Count",
            ]
        )
        t0 = 1797788000
        for i in range(300):
            w.writerow([t0 + i, 10 + (i % 5), "", "Aggregated", rps, 0.0, p50, p95, p99, (i + 1) * 10, http_5xx])

    # server_metrics.csv
    with (run_dir / "server_metrics.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "ts",
                "channel",
                "tenant_id",
                "action",
                "risk_score",
                "server_latency_ms",
                "client_latency_ms",
                "degraded_mode",
                "replayed",
                "status_code",
            ]
        )
        t0 = 1797788000.0
        for i in range(120):
            code = 500 if (http_5xx > 0 and i == 10) else 200
            w.writerow([f"{t0 + i:.3f}", "evaluate[pos]", "t1", "APPROVE", "0.10", server_p99, p95, 0, 0, code])

    if with_failures:
        with (run_dir / "locust_failures.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Method", "Name", "Error", "Occurrences", "First Seen", "Last Seen"])
            w.writerow(["POST", "evaluate[pos]", "HTTPError(500)", "3", "1797788010", "1797788050"])
        with (run_dir / "locust_exceptions.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Count", "Message", "Traceback", "Nodes"])
            w.writerow(["1", "ConnectionResetError", "Traceback...", "local"])

    return run_dir


def test_timeseries_downsampling_cache_and_failures(tmp_path: Path) -> None:
    clear_timeseries_cache()
    run_dir = _make_sample_run(tmp_path, "20261220_120000_S04", with_failures=True)

    ts1 = load_run_timeseries(run_dir, max_points=60)
    assert ts1["run_id"] == "20261220_120000_S04"
    assert len(ts1["history"]) == 60
    assert ts1["peak_rps"] == 25.0
    assert ts1["duration_sec"] == 299.0
    assert len(ts1["server_latency"]) > 0
    assert ts1["available_series"]["history"] is True
    assert ts1["available_series"]["pg_activity"] is False
    assert ts1["available_series"]["pgmq"] is False
    assert len(ts1["capacity_curve"]) > 0

    # Cache hit returns same object
    ts2 = load_run_timeseries(run_dir, max_points=60)
    assert ts2 is ts1

    fails = parse_run_failures(run_dir)
    assert fails["total_failures_types"] == 1
    assert fails["failures"][0]["occurrences"] == 3
    assert fails["total_exceptions_types"] == 1


def test_compare_runs_verdicts_and_extended_deltas(tmp_path: Path) -> None:
    base = _make_sample_run(tmp_path, "run_base", rps=25.0, p50=20.0, p95=50.0, p99=80.0, server_p99=12.0, passed=True)
    reg = _make_sample_run(
        tmp_path, "run_reg", rps=22.0, p50=25.0, p95=70.0, p99=120.0, server_p99=20.0, http_5xx=2, passed=False
    )
    imp = _make_sample_run(tmp_path, "run_imp", rps=32.0, p50=15.0, p95=35.0, p99=55.0, server_p99=8.0, passed=True)
    neu = _make_sample_run(tmp_path, "run_neu", rps=25.5, p50=20.5, p95=51.0, p99=82.0, server_p99=12.2, passed=True)

    diff_reg = compare_runs(base, reg)
    assert diff_reg["verdict"] == "REGRESSED"
    assert diff_reg["aggregate_diff"]["delta_p99_ms"] == 40.0
    assert diff_reg["aggregate_diff"]["delta_http_5xx"] == 2
    assert diff_reg["channels"][0]["status_change"] == "PASS->FAIL"
    assert len(diff_reg["validators_diff"]) == 2
    assert len(diff_reg["action_distribution_diff"]) == 3

    diff_imp = compare_runs(base, imp)
    assert diff_imp["verdict"] == "IMPROVED"
    assert diff_imp["aggregate_diff"]["delta_p99_ms"] == -25.0

    diff_neu = compare_runs(base, neu)
    assert diff_neu["verdict"] == "NEUTRAL"


def test_web_v2_endpoints_overview_artifacts_bundle_delete_validate_sse(tmp_path: Path) -> None:
    _make_sample_run(tmp_path, "20261220_120000_S04_base", rps=25.0, p99=80.0, passed=True)
    _make_sample_run(tmp_path, "20261220_120500_S04_cand", rps=30.0, p99=60.0, passed=True, with_failures=True)

    client = TestClient(create_web_app(results_dir=tmp_path))

    # Security headers present on responses
    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    assert r_ov.headers["X-Content-Type-Options"] == "nosniff"
    assert r_ov.headers["X-Frame-Options"] == "DENY"
    assert r_ov.headers["Referrer-Policy"] == "no-referrer"
    assert r_ov.headers["Content-Security-Policy"] == CSP_POLICY

    ov = r_ov.json()
    assert ov["kpis"]["total_runs"] == 2
    assert ov["kpis"]["pass_rate_pct"] == 100.0
    assert ov["kpis"]["best_tps"]["rps"] == 30.0
    assert len(ov["trend"]) == 2
    assert len(ov["recent_runs"]) == 2

    # Timeseries & failures
    r_ts = client.get("/api/results/20261220_120500_S04_cand/timeseries?max_points=50")
    assert r_ts.status_code == 200
    assert len(r_ts.json()["history"]) == 50

    r_fail = client.get("/api/results/20261220_120500_S04_cand/failures")
    assert r_fail.status_code == 200
    assert r_fail.json()["total_failures_types"] == 1

    # Artifacts download & security checks
    r_art = client.get("/api/results/20261220_120500_S04_cand/artifacts/summary.json")
    assert r_art.status_code == 200
    assert "20261220_120500_S04_cand" in r_art.text

    r_bad_ext = client.get("/api/results/20261220_120500_S04_cand/artifacts/secret.py")
    assert r_bad_ext.status_code == 400

    r_trav = client.get("/api/results/20261220_120500_S04_cand/artifacts/../../pyproject.toml")
    assert r_trav.status_code in (400, 404)

    # ZIP bundle
    r_zip = client.get("/api/results/20261220_120500_S04_cand/bundle")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith("summary.json") for n in names)

    # SSE stream (once=true)
    r_sse = client.get("/api/runs/stream?once=true")
    assert r_sse.status_code == 200
    assert "text/event-stream" in r_sse.headers["content-type"]
    assert "event: snapshot" in r_sse.text

    # Compare endpoint
    r_cmp = client.get(
        "/api/compare",
        params={"baseline": "20261220_120000_S04_base", "candidate": "20261220_120500_S04_cand"},
    )
    assert r_cmp.status_code == 200
    assert r_cmp.json()["verdict"] == "IMPROVED"

    # YAML validate endpoint
    r_val_ok = client.post(
        "/api/configs/validate",
        json={"path": "environments/local.yaml", "content": "name: local\ntarget_url: http://127.0.0.1:8000\n"},
    )
    assert r_val_ok.status_code == 200
    assert r_val_ok.json()["valid"] is True
    assert r_val_ok.json()["schema"] == "EnvironmentConfig"

    r_val_bad = client.post(
        "/api/configs/validate",
        json={"path": "levels.yaml", "content": "levels:\n  L0:\n    name: bad\n    target_tps: -5\n"},
    )
    assert r_val_bad.status_code == 200
    assert r_val_bad.json()["valid"] is False

    # Health check rejects invalid scheme
    r_hc_bad = client.get("/api/health-check", params={"target_url": "file:///etc/passwd"})
    assert r_hc_bad.status_code == 400

    # Delete run
    r_del = client.delete("/api/results/20261220_120000_S04_base")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert not (tmp_path / "20261220_120000_S04_base").exists()


def test_optional_console_auth_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONSOLE_AUTH_TOKEN", "super-secret-bank-token")
    client = TestClient(create_web_app(results_dir=tmp_path))

    # Auth status is public
    st = client.get("/api/auth/status")
    assert st.status_code == 200
    assert st.json() == {"auth_enabled": True, "authenticated": False}

    # Protected API rejects unauthenticated
    assert client.get("/api/overview").status_code == 401

    # Bearer token works
    r_ok = client.get("/api/overview", headers={"Authorization": "Bearer super-secret-bank-token"})
    assert r_ok.status_code == 200

    # Wrong login token fails
    assert client.post("/api/auth/login", json={"token": "wrong"}).status_code == 401

    # Cookie login works
    r_login = client.post("/api/auth/login", json={"token": "super-secret-bank-token"})
    assert r_login.status_code == 200
    assert client.get("/api/overview").status_code == 200

    # Logout clears cookie
    client.post("/api/auth/logout")
    assert client.get("/api/overview").status_code == 401


def test_phase2_design_system_app_shell_offline_and_csp(tmp_path: Path) -> None:
    client = TestClient(create_web_app(results_dir=tmp_path))

    r_root = client.get("/")
    assert r_root.status_code == 200
    html = r_root.text
    assert "PreviTrace Stress Suite" in html
    assert 'data-theme="light"' in html
    assert "/static/vendor/chart.umd.min.js" in html
    assert "/static/js/app.js" in html

    # Zero external CDN links or scripts
    assert "cdn.jsdelivr.net" not in html
    assert "unpkg.com" not in html
    assert "fonts.googleapis.com" not in html

    # All core static assets served locally
    for asset in (
        "/static/vendor/chart.umd.min.js",
        "/static/css/tokens.css",
        "/static/css/layout.css",
        "/static/css/components.css",
        "/static/js/app.js",
        "/static/js/api.js",
        "/static/js/ui.js",
        "/static/js/charts.js",
    ):
        resp = client.get(asset)
        assert resp.status_code == 200, f"Missing static asset: {asset}"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"

    tokens_css = client.get("/static/css/tokens.css").text
    assert "tabular-nums" in tokens_css
    assert "#0B192C" in tokens_css

    # All Phase 3 & Phase 4 view modules served cleanly, CSP-safe (no inline onclick) & offline
    for view_asset in (
        "/static/js/views/overview.js",
        "/static/js/views/runner.js",
        "/static/js/views/results.js",
        "/static/js/views/runDetail.js",
        "/static/js/views/compare.js",
        "/static/js/views/catalog.js",
        "/static/js/views/config.js",
    ):
        resp = client.get(view_asset)
        assert resp.status_code == 200, f"Missing view asset: {view_asset}"
        assert "onclick=" not in resp.text.lower()
        assert "cdn.jsdelivr.net" not in resp.text
        assert "unpkg.com" not in resp.text


def test_phase5_executive_html_report_svg_a4_and_xss_safe(tmp_path: Path) -> None:
    from stress.report.html_report import render_html_report

    run_dir = _make_sample_run(tmp_path, "20261220_130000_S04_exec", rps=42.5, p99=78.0, passed=True)
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    summary["tag"] = '<script>alert("xss")</script>'

    out = render_html_report(summary, run_dir / "report.html")
    html = out.read_text(encoding="utf-8")

    # Corporate A4 print-ready & zero JS / zero CDN
    assert "@page { size: A4;" in html
    assert "@media print" in html
    assert "break-inside: avoid" in html
    assert "tabular-nums" in html
    assert "<script>" not in html
    assert "&lt;script&gt;alert(" in html
    assert "cdn.jsdelivr.net" not in html

    # Automatic narrative & 3 inline SVG charts + brand logo SVG
    assert "Se procesaron 3,000 transacciones" in html
    assert html.count("<svg ") >= 4


def test_phase6_timeseries_performance_large_run(tmp_path: Path) -> None:
    import time

    clear_timeseries_cache()
    run_dir = tmp_path / "20261220_140000_S06_large"
    run_dir.mkdir()

    # 14,000 rows in server_metrics.csv
    with (run_dir / "server_metrics.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "ts",
                "channel",
                "tenant_id",
                "action",
                "risk_score",
                "server_latency_ms",
                "client_latency_ms",
                "degraded_mode",
                "replayed",
                "status_code",
            ]
        )
        t0 = 1797788000.0
        for i in range(14000):
            w.writerow([f"{t0 + i * 0.02:.3f}", "evaluate[pos]", "t1", "APPROVE", "0.05", "11.2", "42.5", 0, 0, 200])

    # First call (uncached)
    t_start = time.perf_counter()
    data1 = load_run_timeseries(run_dir, max_points=240)
    uncached_ms = (time.perf_counter() - t_start) * 1000.0
    assert len(data1["server_latency"]) > 0
    assert len(data1["server_latency"]) <= 240
    assert uncached_ms < 500.0

    # Second call (mtime cache hit) must be < 50 ms
    t_cached = time.perf_counter()
    data2 = load_run_timeseries(run_dir, max_points=240)
    cached_ms = (time.perf_counter() - t_cached) * 1000.0
    assert data2 is data1
    assert cached_ms < 50.0


def test_phase4_report_confusion_matrix_coverage_and_web_fpr(tmp_path: Path) -> None:
    from stress.datagen.fraud import FraudManifestRecorder
    from stress.report.html_report import render_html_report
    from stress.validate import validate_fraud_detection

    run_dir = _make_sample_run(tmp_path, "20261220_150000_S04_det", rps=35.0, p99=62.0, passed=True)
    rec = FraudManifestRecorder(run_dir / "fraud_manifest.jsonl")
    rec.record(
        tenant_id="t1",
        event_id="ev-1",
        pattern="impossible_travel_card",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="REVIEW",
        risk_score=80.0,
        sequence_id="seq-1",
        step_index=1,
        total_steps=2,
        channel="pos",
        difficulty="stealth",
        typology="geo_velocity",
        is_negative_control=False,
        expected_rule_ids=("R_GEO",),
        actual_rule_ids=["R_GEO"],
        detected_at_step=1,
        eval_target=True,
    )
    rec.record(
        tenant_id="t1",
        event_id="ev-2",
        pattern="neg_legit_traveler",
        expected_actions=("APPROVE",),
        actual_action="APPROVE",
        risk_score=8.0,
        sequence_id="seq-2",
        step_index=0,
        total_steps=1,
        channel="pos",
        difficulty="negative_control",
        typology="negative_control",
        is_negative_control=True,
        eval_target=True,
    )

    det = validate_fraud_detection(run_dir)
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    summary["validators"] = [{"check": "idempotency", "passed": True}, det]
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")

    # New format renders Confusion Matrix, Difficulty breakdown, and Coverage Matrix
    out = render_html_report(summary, run_dir / "report.html")
    html = out.read_text(encoding="utf-8")
    assert "Matriz de Confusión" in html
    assert "Verdaderos Positivos (TP)" in html
    assert "Matriz de Cobertura (Canal × Tipología)" in html
    assert "impossible_travel_card" in html
    assert "neg_legit_traveler" in html
    assert "geo_velocity" in html

    # Legacy summary without confusion_matrix/by_pattern still renders without errors
    legacy_dir = _make_sample_run(tmp_path, "20261220_110000_S04_legacy", rps=20.0, p99=75.0, passed=True)
    legacy_summary = json.loads((legacy_dir / "summary.json").read_text(encoding="utf-8"))
    legacy_out = render_html_report(legacy_summary, legacy_dir / "report.html")
    assert legacy_out.is_file() and "Resumen Ejecutivo" in legacy_out.read_text(encoding="utf-8")

    # Web API exposes latest_fraud_fpr_pct and full catalog metadata
    client = TestClient(create_web_app(results_dir=tmp_path))
    ov = client.get("/api/overview").json()
    assert ov["kpis"]["latest_fraud_recall_pct"] == 100.0
    assert ov["kpis"]["latest_fraud_fpr_pct"] == 0.0

    cat = client.get("/api/catalog").json()
    assert len(cat["fraud_patterns"]) >= 34
    sample_pat = cat["fraud_patterns"]["impossible_travel_card"]
    assert sample_pat["typology"] == "geo_velocity"
    assert sample_pat["difficulty"] == "stealth"
    assert sample_pat["channels"] == ["pos"]
    assert sample_pat["is_negative_control"] is False




