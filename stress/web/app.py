"""FastAPI Web UI server for configuring, running, monitoring, and comparing PreviTrace stress tests."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import sys
import time
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from stress.report.compare import compare_runs
from stress.report.timeseries import clear_timeseries_cache, load_run_timeseries, parse_run_failures
from stress.settings import (
    CONFIG_DIR,
    PROJECT_ROOT,
    RESULTS_DIR,
    EnvironmentConfig,
    LevelConfig,
    MixConfig,
    ScenarioConfig,
    SLOProfile,
    load_environment,
    load_fraud_patterns,
    load_levels,
    load_mix,
    load_scenarios,
    load_slos,
    validate_fraud_patterns_dict,
)
from stress.web.job_manager import JobManager
from stress.web.schemas import (
    AuthLoginRequest,
    ConfigUpdateRequest,
    ConfigValidateRequest,
    CredentialsUpdateRequest,
    RunRequest,
    SeedRequest,
)
from stress.web.security import (
    ALLOWED_ARTIFACT_EXTENSIONS,
    AUTH_COOKIE_NAME,
    ENV_FILE,
    SecurityHeadersAndAuthMiddleware,
    get_configured_auth_token,
    is_request_authenticated,
    read_dotenv_dict,
    safe_resolve_under,
    validate_health_check_url,
    verify_token,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _write_dotenv_dict(data: dict[str, str]) -> None:
    lines = ["# Managed by PreviTrace Stress Suite Web UI (gitignored)"]
    for k, v in data.items():
        if v:
            lines.append(f"{k}={v}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _mask_secret(secret: str) -> str:
    if not secret:
        return ""
    if len(secret) <= 12:
        return "*" * len(secret)
    return f"{secret[:14]}...{secret[-4:]}"


def _validate_yaml_content(rel_path: str, content: str) -> dict[str, Any]:
    """Validate YAML syntax and matching Pydantic schema when applicable."""
    try:
        parsed = yaml.safe_load(content)
    except Exception as exc:
        return {"valid": False, "error": f"Error de sintaxis YAML: {exc}", "schema": None}

    if not isinstance(parsed, dict):
        return {
            "valid": False,
            "error": "El archivo YAML debe definir un objeto raíz (mapping).",
            "schema": None,
        }

    norm = rel_path.replace("\\", "/").lstrip("/")
    schema_name: str | None = None
    try:
        if norm.startswith("environments/"):
            schema_name = "EnvironmentConfig"
            EnvironmentConfig.model_validate(parsed)
        elif norm.startswith("mixes/"):
            schema_name = "MixConfig"
            MixConfig.model_validate(parsed)
        elif norm == "levels.yaml":
            schema_name = "LevelsCatalog"
            levels_raw = parsed.get("levels", parsed)
            if not isinstance(levels_raw, dict):
                raise ValueError("'levels' debe ser un mapping.")
            for lv in levels_raw.values():
                LevelConfig.model_validate(lv)
        elif norm == "slos.yaml":
            schema_name = "SLOCatalog"
            profiles_raw = parsed.get("profiles", parsed)
            if not isinstance(profiles_raw, dict):
                raise ValueError("'profiles' debe ser un mapping.")
            for prof in profiles_raw.values():
                SLOProfile.model_validate(prof)
        elif norm == "fraud_patterns.yaml" or norm.startswith("fraud_patterns/"):
            schema_name = "FraudPatternsCatalog"
            pats_raw = parsed.get("patterns", parsed)
            validate_fraud_patterns_dict(pats_raw)
        elif norm.startswith("scenarios/"):
            schema_name = "ScenariosCatalog"
            sc_raw = parsed.get("scenarios", parsed)
            if not isinstance(sc_raw, dict):
                raise ValueError("'scenarios' debe ser un mapping.")
            for key, sc in sc_raw.items():
                if isinstance(sc, dict):
                    ScenarioConfig.model_validate({"key": key, **sc})
    except Exception as exc:
        return {"valid": False, "error": f"Validación de esquema ({schema_name}): {exc}", "schema": schema_name}

    return {"valid": True, "error": None, "schema": schema_name}


def _extract_validator_highlights(validators: list[dict[str, Any]]) -> dict[str, Any]:
    detection_recall: float | None = None
    detection_fpr: float | None = None
    idempotency_passed: bool | None = None
    all_passed = True
    for v in validators or []:
        if v.get("passed") is False:
            all_passed = False
        chk = v.get("check")
        if chk == "detection":
            if v.get("overall_recall_pct") is not None:
                detection_recall = float(v["overall_recall_pct"])
            if v.get("fpr_pct") is not None:
                detection_fpr = float(v["fpr_pct"])
        elif chk == "idempotency":
            idempotency_passed = bool(v.get("passed"))
    return {
        "detection_recall_pct": detection_recall,
        "detection_fpr_pct": detection_fpr,
        "idempotency_passed": idempotency_passed,
        "all_passed": all_passed if validators else None,
        "count": len(validators or []),
    }


def _weighted_server_p99(channels: list[dict[str, Any]]) -> float:
    weighted = 0.0
    total = 0
    for ch in channels or []:
        sp99 = float(ch.get("server_p99_ms", 0.0) or 0.0)
        reqs = int(ch.get("requests", 0) or 0)
        if sp99 > 0 and reqs > 0:
            weighted += sp99 * reqs
            total += reqs
    return round(weighted / total, 2) if total > 0 else 0.0


def _load_all_summaries(results_dir: Path) -> list[dict[str, Any]]:
    if not results_dir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for entry in sorted(results_dir.iterdir(), reverse=True):
        if not entry.is_dir():
            continue
        summary_file = entry / "summary.json"
        if not summary_file.is_file():
            continue
        try:
            data = json.loads(summary_file.read_text(encoding="utf-8"))
            data["_entry_name"] = entry.name
            data["_has_html_report"] = (entry / "report.html").is_file()
            items.append(data)
        except Exception:
            continue
    return items


def create_web_app(results_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="PreviTrace Stress Suite Console", version="0.1.0")
    app.add_middleware(SecurityHeadersAndAuthMiddleware)

    active_results_dir = (results_dir or RESULTS_DIR).resolve()
    jobs = JobManager(results_dir=active_results_dir)

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_file = STATIC_DIR / "index.html"
        return HTMLResponse(html_file.read_text(encoding="utf-8"))

    # ── Auth endpoints (optional CONSOLE_AUTH_TOKEN) ──────────────────────
    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        enabled = bool(get_configured_auth_token())
        return {
            "auth_enabled": enabled,
            "authenticated": is_request_authenticated(request) if enabled else True,
        }

    @app.post("/api/auth/login")
    def auth_login(body: AuthLoginRequest, response: Response) -> dict[str, Any]:
        expected = get_configured_auth_token()
        if not expected:
            return {"authenticated": True, "auth_enabled": False}
        if not verify_token(body.token.strip(), expected):
            raise HTTPException(status_code=401, detail="Token de acceso inválido.")
        response.set_cookie(
            key=AUTH_COOKIE_NAME,
            value=body.token.strip(),
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {"authenticated": True, "auth_enabled": True}

    @app.post("/api/auth/logout")
    def auth_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
        return {"authenticated": False}

    # ── Catalog & Health ──────────────────────────────────────────────────
    @app.get("/api/catalog")
    def get_catalog() -> dict[str, Any]:
        env_dir = CONFIG_DIR / "environments"
        envs = {}
        for p in sorted(env_dir.glob("*.yaml")):
            ecfg = load_environment(p.stem)
            envs[p.stem] = ecfg.model_dump()

        mixes = {}
        for p in sorted((CONFIG_DIR / "mixes").glob("*.yaml")):
            mcfg = load_mix(p.stem)
            mixes[p.stem] = mcfg.model_dump()

        levels = {k: v.model_dump() for k, v in load_levels().items()}
        scenarios = {k: v.model_dump() for k, v in load_scenarios().items()}
        slos = {k: v.model_dump() for k, v in load_slos().items()}
        fraud_patterns = load_fraud_patterns()

        dotenv = read_dotenv_dict()
        return {
            "environments": envs,
            "levels": levels,
            "mixes": mixes,
            "scenarios": scenarios,
            "slos": slos,
            "fraud_patterns": fraud_patterns,
            "credentials_status": {
                "demo_tenant_id": dotenv.get("DEMO_TENANT_ID", ""),
                "demo_api_key_masked": _mask_secret(dotenv.get("DEMO_API_KEY", "")),
                "has_demo_key": bool(dotenv.get("DEMO_API_KEY")),
                "has_local_keys_file": (PROJECT_ROOT / ".stress_keys.json").is_file(),
            },
        }

    @app.get("/api/health-check")
    def health_check(target_url: str = Query(...)) -> dict[str, Any]:
        clean_base = validate_health_check_url(target_url)
        url = f"{clean_base}/health"
        t0 = time.perf_counter()
        try:
            resp = httpx.get(url, timeout=5.0)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return {
                "ok": resp.status_code == 200,
                "status_code": resp.status_code,
                "latency_ms": ms,
                "url": url,
                "body": resp.text[:200],
            }
        except httpx.TimeoutException:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": 0.0,
                "url": url,
                "error": "Timeout al conectar con el SUT (5s).",
            }
        except httpx.RequestError as exc:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": 0.0,
                "url": url,
                "error": f"Error de conexión: {exc.__class__.__name__}",
            }

    # ── Executive Overview ────────────────────────────────────────────────
    @app.get("/api/overview")
    def get_overview(limit: int = Query(default=15, ge=1, le=100)) -> dict[str, Any]:
        summaries = _load_all_summaries(active_results_dir)
        total = len(summaries)
        passed = sum(1 for s in summaries if bool(s.get("overall_passed", False)))
        failed = total - passed
        pass_rate = round((passed / total) * 100.0, 1) if total > 0 else 0.0

        best_tps: dict[str, Any] | None = None
        for s in summaries:
            agg = s.get("aggregate", {}) or {}
            rps = float(agg.get("rps", 0.0) or 0.0)
            if best_tps is None or rps > best_tps["rps"]:
                best_tps = {
                    "rps": round(rps, 2),
                    "p99_ms": float(agg.get("p99_ms", 0.0) or 0.0),
                    "run_id": s.get("run_id", s.get("_entry_name")),
                    "scenario_id": (s.get("scenario") or {}).get("id", ""),
                    "tag": s.get("tag", ""),
                    "overall_status": s.get("overall_status", "UNKNOWN"),
                }

        recent_window = summaries[:limit]
        recent_5xx = sum(int((s.get("global_metrics") or {}).get("http_5xx_count", 0) or 0) for s in recent_window)
        recent_429 = sum(int((s.get("global_metrics") or {}).get("http_429_count", 0) or 0) for s in recent_window)

        latest_fraud_recall: float | None = None
        latest_fraud_fpr: float | None = None
        latest_idempotency: bool | None = None
        for s in summaries:
            vh = _extract_validator_highlights(s.get("validators", []))
            if latest_fraud_recall is None and vh["detection_recall_pct"] is not None:
                latest_fraud_recall = vh["detection_recall_pct"]
            if latest_fraud_fpr is None and vh["detection_fpr_pct"] is not None:
                latest_fraud_fpr = vh["detection_fpr_pct"]
            if latest_idempotency is None and vh["idempotency_passed"] is not None:
                latest_idempotency = vh["idempotency_passed"]
            if latest_fraud_recall is not None and latest_fraud_fpr is not None and latest_idempotency is not None:
                break

        latest_summary = summaries[0] if summaries else None
        latest_block: dict[str, Any] | None = None
        if latest_summary is not None:
            agg = latest_summary.get("aggregate", {}) or {}
            latest_block = {
                "run_id": latest_summary.get("run_id", latest_summary.get("_entry_name")),
                "tag": latest_summary.get("tag", ""),
                "scenario_id": (latest_summary.get("scenario") or {}).get("id", ""),
                "overall_status": latest_summary.get("overall_status", "UNKNOWN"),
                "rps": float(agg.get("rps", 0.0) or 0.0),
                "p50_ms": float(agg.get("p50_ms", 0.0) or 0.0),
                "p95_ms": float(agg.get("p95_ms", 0.0) or 0.0),
                "p99_ms": float(agg.get("p99_ms", 0.0) or 0.0),
                "server_p99_ms": _weighted_server_p99(latest_summary.get("channels", [])),
            }

        trend = [
            {
                "run_id": s.get("run_id", s.get("_entry_name")),
                "tag": s.get("tag", ""),
                "scenario_id": (s.get("scenario") or {}).get("id", ""),
                "rps": float((s.get("aggregate") or {}).get("rps", 0.0) or 0.0),
                "p50_ms": float((s.get("aggregate") or {}).get("p50_ms", 0.0) or 0.0),
                "p95_ms": float((s.get("aggregate") or {}).get("p95_ms", 0.0) or 0.0),
                "p99_ms": float((s.get("aggregate") or {}).get("p99_ms", 0.0) or 0.0),
                "overall_status": s.get("overall_status", "UNKNOWN"),
                "overall_passed": bool(s.get("overall_passed", False)),
            }
            for s in reversed(recent_window)
        ]

        recent_runs = [
            {
                "run_id": s.get("run_id", s.get("_entry_name")),
                "tag": s.get("tag", ""),
                "overall_status": s.get("overall_status", "UNKNOWN"),
                "overall_passed": bool(s.get("overall_passed", False)),
                "scenario": s.get("scenario", {}),
                "sut": s.get("sut", {}),
                "aggregate": s.get("aggregate", {}),
                "global_metrics": s.get("global_metrics", {}),
                "validator_highlights": _extract_validator_highlights(s.get("validators", [])),
                "has_html_report": bool(s.get("_has_html_report", False)),
            }
            for s in summaries[:8]
        ]

        return {
            "kpis": {
                "total_runs": total,
                "passed_runs": passed,
                "failed_runs": failed,
                "pass_rate_pct": pass_rate,
                "best_tps": best_tps,
                "latest": latest_block,
                "latest_fraud_recall_pct": latest_fraud_recall,
                "latest_fraud_fpr_pct": latest_fraud_fpr,
                "latest_idempotency_passed": latest_idempotency,
                "recent_http_5xx": recent_5xx,
                "recent_http_429": recent_429,
                "window_size": len(recent_window),
            },
            "trend": trend,
            "recent_runs": recent_runs,
        }

    # ── Execution & Live SSE Streaming ────────────────────────────────────
    @app.post("/api/runs")
    def start_run(req: RunRequest) -> dict[str, Any]:
        cmd = [
            sys.executable,
            "-m",
            "stress.cli",
            "run",
            "--scenario",
            req.scenario,
            "--env",
            req.env,
            "--workers",
            str(req.workers),
        ]
        if req.level:
            cmd.extend(["--level", req.level])
        if req.level_from:
            cmd.extend(["--level-from", req.level_from])
        if req.level_to:
            cmd.extend(["--level-to", req.level_to])
        if req.tps is not None:
            cmd.extend(["--tps", str(req.tps)])
        if req.users is not None:
            cmd.extend(["--users", str(req.users)])
        if req.duration is not None:
            cmd.extend(["--duration", str(req.duration)])
        if req.step_duration is not None:
            cmd.extend(["--step-duration", str(req.step_duration)])
        if req.fraud_ratio is not None:
            cmd.extend(["--fraud-ratio", str(req.fraud_ratio)])
        if req.tenants is not None:
            cmd.extend(["--tenants", str(req.tenants)])
        if req.slo_profile:
            cmd.extend(["--slo-profile", req.slo_profile])
        if req.manage_sut:
            cmd.append("--manage-sut")
        if req.sut_workers is not None:
            cmd.extend(["--sut-workers", str(req.sut_workers)])
        if req.sut_pool is not None:
            cmd.extend(["--sut-pool", str(req.sut_pool)])
        if req.velocity_backend:
            cmd.extend(["--velocity-backend", req.velocity_backend])
        if req.ml_timeout_ms is not None:
            cmd.extend(["--ml-timeout-ms", str(req.ml_timeout_ms)])
        if req.tag:
            cmd.extend(["--tag", req.tag])
        if req.allow_prod:
            cmd.append("--allow-prod")
        if req.confirm_tenant:
            cmd.extend(["--confirm-tenant", req.confirm_tenant])

        extra_env: dict[str, str] = {}
        if req.target_url_override:
            extra_env["TARGET_URL"] = req.target_url_override.strip()

        jobs.start(
            job_type="run",
            cmd=cmd,
            extra_env=extra_env,
            metadata={"scenario": req.scenario, "env": req.env, "tag": req.tag},
        )
        return {"started": True, "command": " ".join(cmd)}

    @app.post("/api/seed")
    def start_seed(req: SeedRequest) -> dict[str, Any]:
        cmd = [
            sys.executable,
            "-m",
            "stress.cli",
            "seed",
            "--env",
            req.env,
            "--tenants",
            str(req.tenants),
            "--history-events",
            str(req.history_events),
        ]
        jobs.start(job_type="seed", cmd=cmd, metadata={"env": req.env})
        return {"started": True, "command": " ".join(cmd)}

    @app.get("/api/runs/active")
    def get_active_run() -> dict[str, Any]:
        return jobs.snapshot()

    @app.get("/api/runs/stream")
    async def stream_active_run(
        request: Request,
        once: bool = Query(default=False, description="Emit initial snapshot and close stream (for tests/checks)."),
    ) -> StreamingResponse:
        async def event_generator() -> AsyncIterator[str]:
            snap = jobs.snapshot()
            last_seq = int(snap.get("log_seq", 0))
            last_status = snap.get("status")
            yield f"event: snapshot\ndata: {json.dumps(snap)}\n\n"

            live = jobs.get_live_metrics()
            if live:
                yield f"event: metrics\ndata: {json.dumps(live)}\n\n"

            if once:
                return

            tick = 0
            while True:
                if await request.is_disconnected():
                    break
                await asyncio.sleep(1.0)
                tick += 1

                new_seq, new_lines = jobs.logs_since(last_seq)
                if new_lines:
                    last_seq = new_seq
                    yield f"event: logs\ndata: {json.dumps({'seq': new_seq, 'lines': new_lines})}\n\n"

                cur = jobs.snapshot()
                status_payload = {
                    "status": cur["status"],
                    "job_type": cur["job_type"],
                    "elapsed_s": cur["elapsed_s"],
                    "returncode": cur["returncode"],
                    "run_id": cur["run_id"],
                    "metadata": cur["metadata"],
                }
                if cur["status"] != last_status or tick % 2 == 0:
                    last_status = cur["status"]
                    yield f"event: status\ndata: {json.dumps(status_payload)}\n\n"

                if tick % 2 == 0 and cur["status"] == "running":
                    metrics = jobs.get_live_metrics()
                    if metrics:
                        yield f"event: metrics\ndata: {json.dumps(metrics)}\n\n"

                if tick % 15 == 0:
                    yield ": keepalive\n\n"

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/runs/stop")
    def stop_active_run() -> dict[str, Any]:
        stopped = jobs.stop()
        return {"stopped": stopped}

    # ── Results, Timeseries, Failures, Artifacts, Bundle, Delete ──────────
    @app.get("/api/results")
    def list_results() -> list[dict[str, Any]]:
        summaries = _load_all_summaries(active_results_dir)
        items: list[dict[str, Any]] = []
        for data in summaries:
            items.append(
                {
                    "run_id": data.get("run_id", data.get("_entry_name")),
                    "tag": data.get("tag", ""),
                    "started_at": data.get("started_at"),
                    "duration_sec": data.get("duration_sec"),
                    "overall_status": data.get("overall_status", "UNKNOWN"),
                    "overall_passed": bool(data.get("overall_passed", False)),
                    "scenario": data.get("scenario", {}),
                    "sut": data.get("sut", {}),
                    "aggregate": data.get("aggregate", {}),
                    "global_metrics": data.get("global_metrics", {}),
                    "validator_highlights": _extract_validator_highlights(data.get("validators", [])),
                    "has_html_report": bool(data.get("_has_html_report", False)),
                }
            )
        return items

    @app.get("/api/results/{run_id}")
    def get_result_detail(run_id: str) -> dict[str, Any]:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        summary_file = run_dir / "summary.json"
        if not summary_file.is_file():
            raise HTTPException(status_code=404, detail="summary.json no disponible.")
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        data["files"] = sorted(p.name for p in run_dir.iterdir() if p.is_file())
        return data

    @app.get("/api/results/{run_id}/timeseries")
    def get_result_timeseries(
        run_id: str,
        max_points: int = Query(default=240, ge=20, le=500),
    ) -> dict[str, Any]:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        return load_run_timeseries(run_dir, max_points=max_points)

    @app.get("/api/results/{run_id}/failures")
    def get_result_failures(
        run_id: str,
        limit: int = Query(default=200, ge=1, le=1000),
    ) -> dict[str, Any]:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        return parse_run_failures(run_dir, limit=limit)

    @app.get("/api/results/{run_id}/report")
    def get_result_html(run_id: str) -> FileResponse:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        report_file = run_dir / "report.html"
        if not run_dir.is_dir() or not report_file.is_file():
            raise HTTPException(status_code=404, detail="Reporte HTML no encontrado.")
        return FileResponse(report_file, media_type="text/html")

    @app.get("/api/results/{run_id}/artifacts/{filename}")
    def download_artifact(run_id: str, filename: str) -> FileResponse:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        artifact = safe_resolve_under(run_dir, filename, allowed_extensions=ALLOWED_ARTIFACT_EXTENSIONS)
        if not artifact.is_file():
            raise HTTPException(status_code=404, detail="Artefacto no encontrado.")
        return FileResponse(artifact, filename=artifact.name)

    @app.get("/api/results/{run_id}/bundle")
    def download_bundle(run_id: str) -> StreamingResponse:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(run_dir.iterdir()):
                if item.is_file() and item.suffix.lower() in ALLOWED_ARTIFACT_EXTENSIONS:
                    zf.write(item, arcname=f"{run_dir.name}/{item.name}")
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{run_dir.name}.zip"'},
        )

    @app.delete("/api/results/{run_id}")
    def delete_result(run_id: str) -> dict[str, Any]:
        run_dir = safe_resolve_under(active_results_dir, run_id)
        if not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        if jobs.is_run_active(run_dir.name):
            raise HTTPException(
                status_code=409,
                detail="No se puede eliminar una corrida que está actualmente en ejecución.",
            )
        shutil.rmtree(run_dir)
        clear_timeseries_cache()
        return {"deleted": True, "run_id": run_dir.name}

    # ── Comparator ────────────────────────────────────────────────────────
    @app.get("/api/compare")
    def api_compare(baseline: str = Query(...), candidate: str = Query(...)) -> dict[str, Any]:
        b_dir = safe_resolve_under(active_results_dir, baseline)
        c_dir = safe_resolve_under(active_results_dir, candidate)
        try:
            return compare_runs(b_dir, c_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ── Configs & Validation ──────────────────────────────────────────────
    @app.get("/api/configs")
    def list_configs() -> list[str]:
        base = CONFIG_DIR.resolve()
        return sorted(str(p.relative_to(base)) for p in base.rglob("*.yaml"))

    @app.post("/api/configs/validate")
    def validate_config_file(body: ConfigValidateRequest) -> dict[str, Any]:
        return _validate_yaml_content(body.path, body.content)

    @app.get("/api/configs/{rel_path:path}")
    def read_config_file(rel_path: str) -> dict[str, str]:
        path = safe_resolve_under(CONFIG_DIR, rel_path, allowed_extensions=(".yaml", ".yml"))
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado.")
        return {"path": rel_path, "content": path.read_text(encoding="utf-8")}

    @app.put("/api/configs/{rel_path:path}")
    def update_config_file(rel_path: str, body: ConfigUpdateRequest) -> dict[str, Any]:
        path = safe_resolve_under(CONFIG_DIR, rel_path, allowed_extensions=(".yaml", ".yml"))
        check = _validate_yaml_content(rel_path, body.content)
        if not check["valid"]:
            raise HTTPException(status_code=422, detail=check["error"])
        path.write_text(body.content, encoding="utf-8")
        return {"saved": True, "path": rel_path}

    # ── Credentials ───────────────────────────────────────────────────────
    @app.get("/api/credentials")
    def get_credentials() -> dict[str, Any]:
        dotenv = read_dotenv_dict()
        return {
            "demo_tenant_id": dotenv.get("DEMO_TENANT_ID", ""),
            "demo_api_key_masked": _mask_secret(dotenv.get("DEMO_API_KEY", "")),
            "has_demo_key": bool(dotenv.get("DEMO_API_KEY")),
            "target_url": dotenv.get("TARGET_URL", ""),
        }

    @app.put("/api/credentials")
    def update_credentials(body: CredentialsUpdateRequest) -> dict[str, Any]:
        dotenv = read_dotenv_dict()
        if body.demo_tenant_id is not None:
            dotenv["DEMO_TENANT_ID"] = body.demo_tenant_id.strip()
        if body.demo_api_key is not None and body.demo_api_key.strip():
            dotenv["DEMO_API_KEY"] = body.demo_api_key.strip()
        if body.target_url is not None:
            if body.target_url.strip():
                dotenv["TARGET_URL"] = body.target_url.strip()
            else:
                dotenv.pop("TARGET_URL", None)
        _write_dotenv_dict(dotenv)
        return {
            "saved": True,
            "demo_tenant_id": dotenv.get("DEMO_TENANT_ID", ""),
            "demo_api_key_masked": _mask_secret(dotenv.get("DEMO_API_KEY", "")),
        }

    return app
