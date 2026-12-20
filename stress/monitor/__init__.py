"""Lightweight CSV observability collectors (PostgreSQL/pgmq, Docker stats, E2E alert probe)."""

from __future__ import annotations

import asyncio
import csv
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx

from stress.settings import EnvironmentConfig, TenantCredential


class TelemetryMonitorSuite:
    """Runs background async CSV collectors during a stress test and stops cleanly afterwards."""

    def __init__(
        self,
        *,
        env_cfg: EnvironmentConfig,
        results_dir: Path,
        primary_tenant: TenantCredential | None = None,
        sample_interval_s: float = 5.0,
        e2e_interval_s: float = 15.0,
    ) -> None:
        self.env_cfg = env_cfg
        self.results_dir = results_dir
        self.primary_tenant = primary_tenant
        self.sample_interval_s = sample_interval_s
        self.e2e_interval_s = e2e_interval_s
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        self.results_dir.mkdir(parents=True, exist_ok=True)
        if self.env_cfg.monitor_postgres and self.env_cfg.pg_dsn:
            self._tasks.append(asyncio.create_task(self._collect_postgres()))
        if self.env_cfg.monitor_docker and self.env_cfg.docker_containers:
            self._tasks.append(asyncio.create_task(self._collect_docker()))
        if self.primary_tenant is not None and self.env_cfg.monitor_postgres and self.env_cfg.pg_dsn:
            self._tasks.append(asyncio.create_task(self._run_e2e_probe()))

    async def stop(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _collect_postgres(self) -> None:
        pgmq_csv = self.results_dir / "pgmq_metrics.csv"
        act_csv = self.results_dir / "pg_activity.csv"

        with pgmq_csv.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(
                ["ts", "queue_name", "queue_length", "newest_msg_age_sec", "oldest_msg_age_sec", "total_messages"]
            )
        with act_csv.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(
                ["ts", "active", "idle", "idle_in_tx", "waiting", "total", "events_mb", "decisions_mb"]
            )

        conn: asyncpg.Connection | None = None
        try:
            conn = await asyncpg.connect(self.env_cfg.pg_dsn)
            while not self._stop.is_set():
                ts = f"{time.time():.3f}"
                try:
                    rows = await conn.fetch("SELECT * FROM pgmq.metrics_all()")
                    with pgmq_csv.open("a", newline="", encoding="utf-8") as fh:
                        w = csv.writer(fh)
                        for r in rows:
                            w.writerow(
                                [
                                    ts,
                                    r["queue_name"],
                                    r["queue_length"],
                                    r["newest_msg_age_sec"] or 0,
                                    r["oldest_msg_age_sec"] or 0,
                                    r["total_messages"],
                                ]
                            )
                except Exception:
                    pass

                try:
                    act = await conn.fetchrow(
                        """
                        SELECT
                            COUNT(*) FILTER (WHERE state = 'active') AS active,
                            COUNT(*) FILTER (WHERE state = 'idle') AS idle,
                            COUNT(*) FILTER (WHERE state = 'idle in transaction') AS idle_in_tx,
                            COUNT(*) FILTER (WHERE wait_event_type IS NOT NULL AND state = 'active') AS waiting,
                            COUNT(*) AS total
                        FROM pg_stat_activity
                        WHERE datname = current_database()
                        """
                    )
                    sizes = await conn.fetchrow(
                        """
                        SELECT
                            ROUND(pg_total_relation_size('telemetry.events')::numeric / 1048576.0, 2) AS events_mb,
                            ROUND(pg_total_relation_size('cases.decisions')::numeric / 1048576.0, 2) AS decisions_mb
                        """
                    )
                    if act and sizes:
                        with act_csv.open("a", newline="", encoding="utf-8") as fh:
                            csv.writer(fh).writerow(
                                [
                                    ts,
                                    act["active"],
                                    act["idle"],
                                    act["idle_in_tx"],
                                    act["waiting"],
                                    act["total"],
                                    float(sizes["events_mb"] or 0),
                                    float(sizes["decisions_mb"] or 0),
                                ]
                            )
                except Exception:
                    pass

                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.sample_interval_s)
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if conn is not None:
                await conn.close()

    async def _collect_docker(self) -> None:
        docker_csv = self.results_dir / "docker_stats.csv"
        with docker_csv.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(["ts", "container", "cpu_pct", "mem_usage", "mem_pct"])

        while not self._stop.is_set():
            ts = f"{time.time():.3f}"
            try:
                proc = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "docker",
                        "stats",
                        "--no-stream",
                        "--format",
                        "{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}}",
                        *self.env_cfg.docker_containers,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=8,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    with docker_csv.open("a", newline="", encoding="utf-8") as fh:
                        w = csv.writer(fh)
                        for line in proc.stdout.strip().splitlines():
                            parts = [p.strip() for p in line.split(",")]
                            if len(parts) == 4:
                                w.writerow([ts, parts[0], parts[1].rstrip("%"), parts[2], parts[3].rstrip("%")])
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.sample_interval_s)
            except TimeoutError:
                pass

    async def _run_e2e_probe(self) -> None:
        """Send an alert-triggering probe and measure how long AlertWorker takes to create cases.alerts."""
        assert self.primary_tenant is not None
        probe_csv = self.results_dir / "e2e_probe.csv"
        with probe_csv.open("w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow(["ts", "decision_id", "action", "api_ms", "alert_e2e_ms", "alert_created"])

        conn: asyncpg.Connection | None = None
        try:
            conn = await asyncpg.connect(self.env_cfg.pg_dsn)
            async with httpx.AsyncClient(base_url=self.env_cfg.target_url, timeout=10.0) as client:
                while not self._stop.is_set():
                    try:
                        await asyncio.wait_for(self._stop.wait(), timeout=self.e2e_interval_s)
                        break
                    except TimeoutError:
                        pass

                    ev_id = str(uuid4())
                    payload = {
                        "event_id": ev_id,
                        "tenant_id": self.primary_tenant.tenant_id,
                        "occurred_at": datetime.now(UTC).isoformat(),
                        "event_type": "a2a_transfer",
                        "channel": "mobile_app",
                        "customer_id": "CUST-E2E-PROBE",
                        "account_id": "ACCT-E2E-PROBE",
                        "amount": "9500.00",
                        "currency": "USD",
                        "country_code": "PA",
                        "external_scores": {"vaa": 95, "device_risk": 0.96},
                        "metadata": {"e2e_probe": True},
                    }
                    t0 = time.perf_counter()
                    try:
                        resp = await client.post(
                            "/v1/decisions/evaluate",
                            json=payload,
                            headers={
                                "X-Tenant-ID": self.primary_tenant.tenant_id,
                                "X-API-Key": self.primary_tenant.api_key,
                                "X-Idempotency-Key": f"probe-{ev_id}",
                            },
                        )
                        api_ms = (time.perf_counter() - t0) * 1000.0
                        if resp.status_code != 200:
                            continue
                        body = resp.json()
                        dec_id = UUID(body["decision_id"])
                        action = str(body.get("action", "APPROVE"))

                        # Poll cases.alerts up to 15s
                        alert_created = False
                        e2e_ms = 0.0
                        deadline = time.perf_counter() + 15.0
                        while time.perf_counter() < deadline:
                            exists = await conn.fetchval(
                                "SELECT EXISTS(SELECT 1 FROM cases.alerts WHERE decision_id = $1)",
                                dec_id,
                            )
                            if exists:
                                alert_created = True
                                e2e_ms = (time.perf_counter() - t0) * 1000.0
                                break
                            await asyncio.sleep(0.25)

                        with probe_csv.open("a", newline="", encoding="utf-8") as fh:
                            csv.writer(fh).writerow(
                                [
                                    f"{time.time():.3f}",
                                    str(dec_id),
                                    action,
                                    f"{api_ms:.2f}",
                                    f"{e2e_ms:.2f}",
                                    int(alert_created),
                                ]
                            )
                    except Exception:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if conn is not None:
                await conn.close()
