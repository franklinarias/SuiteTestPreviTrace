"""Parametrizable SUT launcher, tuning orchestrator (workers, DB pool, Valkey, ML timeout), and chaos injector.

Never modifies PreviTrace source files: injects pool-size tuning cleanly at startup via a thin launcher shim.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from stress.settings import EnvironmentConfig, SUTConfig

_SHIM_SCRIPT = """
import os, sys, asyncpg, uvicorn

_orig_create_pool = asyncpg.create_pool
_max_size = int(os.environ.get("STRESS_DB_POOL_MAX_SIZE", "8"))
_min_size = min(_max_size, int(os.environ.get("STRESS_DB_POOL_MIN_SIZE", "2")))

async def _tuned_create_pool(*args, **kwargs):
    kwargs["max_size"] = _max_size
    kwargs["min_size"] = _min_size
    return await _orig_create_pool(*args, **kwargs)

asyncpg.create_pool = _tuned_create_pool

if __name__ == "__main__":
    uvicorn.run(
        "decision_api.main:app",
        host=os.environ.get("STRESS_API_HOST", "127.0.0.1"),
        port=int(os.environ.get("STRESS_API_PORT", "8000")),
        workers=int(os.environ.get("STRESS_UVICORN_WORKERS", "1")),
        log_level="warning",
    )
"""


class ManagedPreviTraceSUT:
    """Starts and stops a tuned local PreviTrace decision-api (+ optional async-workers) for S14-S17."""

    def __init__(
        self,
        *,
        env_cfg: EnvironmentConfig,
        sut_cfg: SUTConfig,
        start_workers: bool = True,
    ) -> None:
        self.env_cfg = env_cfg
        self.sut_cfg = sut_cfg
        self.start_workers = start_workers
        self._api_proc: subprocess.Popen[bytes] | None = None
        self._worker_proc: subprocess.Popen[bytes] | None = None
        self._shim_path: Path | None = None

    def _build_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.setdefault("ENV", "dev")
        env.setdefault("POSTGRES_HOST", "localhost")
        env.setdefault("POSTGRES_PORT", "5439")
        env.setdefault("POSTGRES_DB", "previtrace")
        env.setdefault("POSTGRES_APP_USER", "previtrace_app")
        env.setdefault("POSTGRES_APP_PASSWORD", "previtrace_app_dev_only")
        env.setdefault("JWT_SECRET_KEY", "dev-only-replace-with-jwt-secret-at-least-32-bytes")
        env.setdefault("API_KEY_PEPPER", "dev-only-replace-with-api-key-pepper-at-least-32-bytes")
        env.setdefault("PCI_TOKENIZATION_PEPPER", "dev-only-replace-with-kms-managed-32-byte-secret")
        env.setdefault("WEBHOOK_MASTER_KEY", "dev-only-webhook-master-key-32bytes!")
        env["VELOCITY_BACKEND"] = self.sut_cfg.velocity_backend
        env["REDIS_URL"] = self.sut_cfg.redis_url
        env["ML_TIMEOUT_MS"] = str(self.sut_cfg.ml_timeout_ms)
        env["STRESS_DB_POOL_MAX_SIZE"] = str(self.sut_cfg.db_pool_max_size)
        env["STRESS_DB_POOL_MIN_SIZE"] = str(min(self.sut_cfg.db_pool_max_size, 2))
        env["STRESS_UVICORN_WORKERS"] = str(self.sut_cfg.uvicorn_workers)
        env["STRESS_API_PORT"] = str(self.sut_cfg.port)
        env["STRESS_API_HOST"] = "127.0.0.1"
        return env

    def start(self, log_dir: Path) -> str:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._shim_path = log_dir / "_previtrace_tuned_launcher.py"
        self._shim_path.write_text(_SHIM_SCRIPT, encoding="utf-8")

        repo = Path(self.env_cfg.previtrace_repo)
        env = self._build_env()

        api_log = (log_dir / "sut_api.log").open("wb")
        self._api_proc = subprocess.Popen(
            ["uv", "run", "python", str(self._shim_path)],
            cwd=str(repo),
            env=env,
            stdout=api_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        if self.start_workers:
            wk_log = (log_dir / "sut_workers.log").open("wb")
            self._worker_proc = subprocess.Popen(
                ["uv", "run", "python", "-m", "async_workers"],
                cwd=str(repo),
                env=env,
                stdout=wk_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

        url = f"http://127.0.0.1:{self.sut_cfg.port}"
        deadline = time.time() + 25.0
        while time.time() < deadline:
            if self._api_proc.poll() is not None:
                raise RuntimeError(f"Managed PreviTrace API exited prematurely (rc={self._api_proc.returncode}).")
            try:
                r = httpx.get(f"{url}/health", timeout=1.5)
                if r.status_code == 200:
                    return url
            except Exception:
                pass
            time.sleep(0.4)

        self.stop()
        raise RuntimeError(f"Timed out waiting for managed PreviTrace API on {url}/health")

    def stop(self) -> None:
        for proc in (self._worker_proc, self._api_proc):
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    proc.wait(timeout=8)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        pass
        self._api_proc = None
        self._worker_proc = None


async def run_chaos_schedule(chaos_cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Execute scheduled lightweight chaos events (e.g. restart container) during a stress run."""
    if not chaos_cfg or not chaos_cfg.get("enabled"):
        return []
    events = sorted(chaos_cfg.get("events", []), key=lambda e: float(e.get("at_second", 0)))
    executed: list[dict[str, Any]] = []
    start = time.monotonic()
    for ev in events:
        wait = float(ev.get("at_second", 0)) - (time.monotonic() - start)
        if wait > 0:
            await asyncio.sleep(wait)
        action = ev.get("action")
        target = str(ev.get("target", ""))
        if action == "restart_container" and target:
            res = await asyncio.to_thread(
                subprocess.run,
                ["docker", "restart", target],
                capture_output=True,
                text=True,
                check=False,
            )
            executed.append(
                {
                    "at_second": round(time.monotonic() - start, 1),
                    "action": action,
                    "target": target,
                    "returncode": res.returncode,
                }
            )
    return executed
