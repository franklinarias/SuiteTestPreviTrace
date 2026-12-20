"""Background subprocess manager for stressctl runs with incremental SSE log streaming and live metrics."""

from __future__ import annotations

import csv
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from stress.settings import PROJECT_ROOT, RESULTS_DIR

_RUN_ID_RE = re.compile(r"results[/\\]([0-9]{8}_[0-9]{6}_[A-Za-z0-9_.-]+)")


def _safe_float(val: str | None, default: float = 0.0) -> float:
    try:
        return float(val) if val not in (None, "", "N/A") else default
    except ValueError:
        return default


def _safe_int(val: str | None, default: int = 0) -> int:
    try:
        return int(float(val)) if val not in (None, "", "N/A") else default
    except ValueError:
        return default


class JobManager:
    """Manages a single active stressctl subprocess with ring-buffer logs, SSE sequencing, and live metrics."""

    def __init__(self, results_dir: Path | None = None) -> None:
        self._results_dir = results_dir or RESULTS_DIR
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._proc: subprocess.Popen[str] | None = None
        self._logs: deque[tuple[int, str]] = deque(maxlen=2500)
        self._log_seq: int = 0
        self._status: str = "idle"  # idle | running | finished | failed | stopped
        self._job_type: str = ""
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._returncode: int | None = None
        self._command_display: str = ""
        self._active_run_id: str | None = None
        self._metadata: dict[str, Any] = {}
        self._known_dirs_before_start: set[str] = set()

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def is_run_active(self, run_id: str) -> bool:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return False
            active_id = self._detect_active_run_id_unlocked()
            return bool(active_id and active_id == run_id)

    def start(
        self,
        *,
        job_type: str,
        cmd: list[str],
        extra_env: dict[str, str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                raise HTTPException(
                    status_code=409,
                    detail="Ya hay una ejecución activa. Detenla antes de iniciar otra.",
                )
            self._logs.clear()
            self._status = "running"
            self._job_type = job_type
            self._started_at = time.time()
            self._finished_at = None
            self._returncode = None
            self._command_display = " ".join(cmd)
            self._active_run_id = None
            self._metadata = dict(metadata or {})
            self._known_dirs_before_start = (
                {p.name for p in self._results_dir.iterdir() if p.is_dir()}
                if self._results_dir.is_dir()
                else set()
            )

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
            self._cond.notify_all()
            t = threading.Thread(target=self._reader_loop, args=(self._proc,), daemon=True)
            t.start()

    def _reader_loop(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\n")
            with self._lock:
                self._log_seq += 1
                self._logs.append((self._log_seq, line))
                if self._active_run_id is None:
                    match = _RUN_ID_RE.search(line)
                    if match:
                        self._active_run_id = match.group(1)
                self._cond.notify_all()
        rc = proc.wait()
        with self._lock:
            self._returncode = rc
            self._finished_at = time.time()
            if self._status == "running":
                self._status = "finished" if rc == 0 else "failed"
            self._detect_active_run_id_unlocked()
            self._cond.notify_all()

    def _detect_active_run_id_unlocked(self) -> str | None:
        if self._active_run_id:
            return self._active_run_id
        if self._job_type != "run" or not self._results_dir.is_dir():
            return None
        candidates = [
            p
            for p in self._results_dir.iterdir()
            if p.is_dir() and p.name not in self._known_dirs_before_start
        ]
        if candidates:
            newest = max(candidates, key=lambda p: p.stat().st_mtime)
            self._active_run_id = newest.name
        return self._active_run_id

    def stop(self) -> bool:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                return False
            self._status = "stopped"
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except Exception:
                self._proc.terminate()
            self._cond.notify_all()
            return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = None
            if self._started_at is not None:
                end = self._finished_at or time.time()
                elapsed = round(end - self._started_at, 1)
            run_id = self._detect_active_run_id_unlocked()
            return {
                "status": self._status,
                "job_type": self._job_type,
                "elapsed_s": elapsed,
                "returncode": self._returncode,
                "command": self._command_display,
                "logs": [line for _, line in self._logs],
                "log_seq": self._log_seq,
                "run_id": run_id,
                "metadata": dict(self._metadata),
                "started_at": self._started_at,
                "finished_at": self._finished_at,
            }

    def logs_since(self, last_seq: int) -> tuple[int, list[str]]:
        with self._lock:
            new_lines = [line for seq, line in self._logs if seq > last_seq]
            return self._log_seq, new_lines

    def get_live_metrics(self) -> dict[str, Any] | None:
        """Read latest live telemetry point from the active run's locust_stats_history.csv."""
        with self._lock:
            run_id = self._detect_active_run_id_unlocked()
        if not run_id:
            return None

        run_dir = self._results_dir / run_id
        hist_file = run_dir / "locust_stats_history.csv"
        if not hist_file.is_file():
            return {"run_id": run_id, "has_data": False}

        last_agg: dict[str, str] | None = None
        try:
            with hist_file.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    if row.get("Name") == "Aggregated":
                        last_agg = row
        except Exception:
            return {"run_id": run_id, "has_data": False}

        if not last_agg:
            return {"run_id": run_id, "has_data": False}

        return {
            "run_id": run_id,
            "has_data": True,
            "ts": _safe_int(last_agg.get("Timestamp")),
            "users": _safe_int(last_agg.get("User Count")),
            "rps": round(_safe_float(last_agg.get("Requests/s")), 2),
            "failures_s": round(_safe_float(last_agg.get("Failures/s")), 3),
            "p50_ms": round(_safe_float(last_agg.get("50%")), 1),
            "p95_ms": round(_safe_float(last_agg.get("95%")), 1),
            "p99_ms": round(_safe_float(last_agg.get("99%")), 1),
            "total_requests": _safe_int(last_agg.get("Total Request Count")),
            "total_failures": _safe_int(last_agg.get("Total Failure Count")),
        }
