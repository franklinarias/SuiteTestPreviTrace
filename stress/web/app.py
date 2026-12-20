"""FastAPI Web UI server for configuring, running, monitoring, and comparing PreviTrace stress tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from stress.report.compare import compare_runs
from stress.settings import (
    CONFIG_DIR,
    PROJECT_ROOT,
    RESULTS_DIR,
    load_environment,
    load_fraud_patterns,
    load_levels,
    load_mix,
    load_scenarios,
    load_slos,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
ENV_FILE = PROJECT_ROOT / ".env"


class RunRequest(BaseModel):
    scenario: str = "S01"
    env: str = "local"
    level: str | None = None
    level_from: str | None = None
    level_to: str | None = None
    tps: float | None = Field(default=None, gt=0)
    users: int | None = Field(default=None, ge=1)
    duration: int | None = Field(default=None, ge=1)
    step_duration: int | None = Field(default=None, ge=5)
    fraud_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    tenants: int | None = Field(default=None, ge=1, le=50)
    workers: int = Field(default=1, ge=1, le=64)
    slo_profile: str | None = None
    manage_sut: bool = False
    sut_workers: int | None = Field(default=None, ge=1, le=16)
    sut_pool: int | None = Field(default=None, ge=1, le=128)
    velocity_backend: str | None = None
    ml_timeout_ms: float | None = Field(default=None, gt=0)
    tag: str = ""
    allow_prod: bool = False
    confirm_tenant: str | None = None
    target_url_override: str | None = None


class SeedRequest(BaseModel):
    env: str = "local"
    tenants: int = Field(default=3, ge=1, le=10)
    history_events: int = Field(default=2000, ge=0, le=50000)


class ConfigUpdateRequest(BaseModel):
    content: str


class CredentialsUpdateRequest(BaseModel):
    demo_tenant_id: str | None = None
    demo_api_key: str | None = None
    target_url: str | None = None


class _JobManager:
    """Manages a single active stressctl subprocess with live ring-buffer log streaming."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._logs: deque[str] = deque(maxlen=2000)
        self._status: str = "idle"  # idle | running | finished | failed | stopped
        self._job_type: str = ""
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._returncode: int | None = None
        self._command_display: str = ""

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def start(self, *, job_type: str, cmd: list[str], extra_env: dict[str, str] | None = None) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise HTTPException(status_code=409, detail="Ya hay una ejecución activa. Detenla antes de iniciar otra.")
            self._logs.clear()
            self._status = "running"
            self._job_type = job_type
            self._started_at = time.time()
            self._finished_at = None
            self._returncode = None
            self._command_display = " ".join(cmd)

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            if extra_env:
                env.update(extra_env)

            self._proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            t = threading.Thread(target=self._reader_loop, args=(self._proc,), daemon=True)
            t.start()

    def _reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            with self._lock:
                self._logs.append(line.rstrip("\n"))
        rc = proc.wait()
        with self._lock:
            self._returncode = rc
            self._finished_at = time.time()
            if self._status == "running":
                self._status = "finished" if rc == 0 else "failed"

    def stop(self) -> bool:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return False
            self._status = "stopped"
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except Exception:
                self._proc.terminate()
            return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = None
            if self._started_at is not None:
                end = self._finished_at or time.time()
                elapsed = round(end - self._started_at, 1)
            return {
                "status": self._status,
                "job_type": self._job_type,
                "elapsed_s": elapsed,
                "returncode": self._returncode,
                "command": self._command_display,
                "logs": list(self._logs),
            }


def _safe_config_path(rel_path: str) -> Path:
    base = CONFIG_DIR.resolve()
    target = (base / rel_path).resolve()
    if not str(target).startswith(str(base) + os.sep) or target.suffix not in (".yaml", ".yml"):
        raise HTTPException(status_code=400, detail="Ruta de configuración inválida.")
    return target


def _read_dotenv_dict() -> dict[str, str]:
    out: dict[str, str] = {}
    if not ENV_FILE.is_file():
        return out
    for raw in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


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


def create_web_app() -> FastAPI:
    app = FastAPI(title="PreviTrace Stress Suite Console", version="0.1.0")
    jobs = _JobManager()

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_file = STATIC_DIR / "index.html"
        return HTMLResponse(html_file.read_text(encoding="utf-8"))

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

        dotenv = _read_dotenv_dict()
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
        url = f"{target_url.rstrip('/')}/health"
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
        except Exception as exc:
            return {"ok": False, "status_code": 0, "latency_ms": 0.0, "url": url, "error": str(exc)}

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

        jobs.start(job_type="run", cmd=cmd, extra_env=extra_env)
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
        jobs.start(job_type="seed", cmd=cmd)
        return {"started": True, "command": " ".join(cmd)}

    @app.get("/api/runs/active")
    def get_active_run() -> dict[str, Any]:
        return jobs.snapshot()

    @app.post("/api/runs/stop")
    def stop_active_run() -> dict[str, Any]:
        stopped = jobs.stop()
        return {"stopped": stopped}

    @app.get("/api/results")
    def list_results() -> list[dict[str, Any]]:
        if not RESULTS_DIR.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for entry in sorted(RESULTS_DIR.iterdir(), reverse=True):
            if not entry.is_dir():
                continue
            summary_file = entry / "summary.json"
            if not summary_file.is_file():
                continue
            try:
                data = json.loads(summary_file.read_text(encoding="utf-8"))
                items.append(
                    {
                        "run_id": data.get("run_id", entry.name),
                        "tag": data.get("tag", ""),
                        "overall_status": data.get("overall_status", "UNKNOWN"),
                        "overall_passed": bool(data.get("overall_passed", False)),
                        "scenario": data.get("scenario", {}),
                        "sut": data.get("sut", {}),
                        "aggregate": data.get("aggregate", {}),
                        "global_metrics": data.get("global_metrics", {}),
                        "has_html_report": (entry / "report.html").is_file(),
                    }
                )
            except Exception:
                continue
        return items

    @app.get("/api/results/{run_id}")
    def get_result_detail(run_id: str) -> dict[str, Any]:
        run_dir = (RESULTS_DIR / run_id).resolve()
        if not str(run_dir).startswith(str(RESULTS_DIR.resolve()) + os.sep) or not run_dir.is_dir():
            raise HTTPException(status_code=404, detail="Corrida no encontrada.")
        summary_file = run_dir / "summary.json"
        if not summary_file.is_file():
            raise HTTPException(status_code=404, detail="summary.json no disponible.")
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        data["files"] = sorted(p.name for p in run_dir.iterdir() if p.is_file())
        return data

    @app.get("/api/results/{run_id}/report")
    def get_result_html(run_id: str) -> FileResponse:
        run_dir = (RESULTS_DIR / run_id).resolve()
        report_file = run_dir / "report.html"
        if not str(run_dir).startswith(str(RESULTS_DIR.resolve()) + os.sep) or not report_file.is_file():
            raise HTTPException(status_code=404, detail="Reporte HTML no encontrado.")
        return FileResponse(report_file, media_type="text/html")

    @app.get("/api/compare")
    def api_compare(baseline: str = Query(...), candidate: str = Query(...)) -> dict[str, Any]:
        b_dir = (RESULTS_DIR / baseline).resolve()
        c_dir = (RESULTS_DIR / candidate).resolve()
        root = str(RESULTS_DIR.resolve()) + os.sep
        if not str(b_dir).startswith(root) or not str(c_dir).startswith(root):
            raise HTTPException(status_code=400, detail="IDs de corrida inválidos.")
        try:
            return compare_runs(b_dir, c_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/configs")
    def list_configs() -> list[str]:
        base = CONFIG_DIR.resolve()
        files = sorted(str(p.relative_to(base)) for p in base.rglob("*.yaml"))
        return files

    @app.get("/api/configs/{rel_path:path}")
    def read_config_file(rel_path: str) -> dict[str, str]:
        path = _safe_config_path(rel_path)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Archivo no encontrado.")
        return {"path": rel_path, "content": path.read_text(encoding="utf-8")}

    @app.put("/api/configs/{rel_path:path}")
    def update_config_file(rel_path: str, body: ConfigUpdateRequest) -> dict[str, Any]:
        path = _safe_config_path(rel_path)
        try:
            parsed = yaml.safe_load(body.content)
            if not isinstance(parsed, dict):
                raise ValueError("El archivo YAML debe definir un objeto raíz (mapping).")
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"YAML inválido: {exc}") from exc
        path.write_text(body.content, encoding="utf-8")
        return {"saved": True, "path": rel_path}

    @app.get("/api/credentials")
    def get_credentials() -> dict[str, Any]:
        dotenv = _read_dotenv_dict()
        return {
            "demo_tenant_id": dotenv.get("DEMO_TENANT_ID", ""),
            "demo_api_key_masked": _mask_secret(dotenv.get("DEMO_API_KEY", "")),
            "has_demo_key": bool(dotenv.get("DEMO_API_KEY")),
            "target_url": dotenv.get("TARGET_URL", ""),
        }

    @app.put("/api/credentials")
    def update_credentials(body: CredentialsUpdateRequest) -> dict[str, Any]:
        dotenv = _read_dotenv_dict()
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
