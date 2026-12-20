"""Shared base class and runtime state for all PreviTrace banking Locust actors."""

from __future__ import annotations

import csv
import json
import os
import random
import threading
import time
import types
from pathlib import Path
from typing import Any
from uuid import uuid4

from locust import FastHttpUser, constant_throughput

from stress.datagen.fraud import FraudManifestRecorder, FraudPatternGenerator
from stress.datagen.population import BankingPopulation
from stress.settings import RuntimePlan, TenantCredential


class RunMetricsSink:
    """Thread-safe lightweight CSV sink for server-reported latency_ms, action, and degraded_mode."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._initialized = False

    def record(
        self,
        *,
        channel: str,
        tenant_id: str,
        action: str,
        risk_score: float,
        server_latency_ms: float,
        client_latency_ms: float,
        degraded_mode: bool,
        replayed: bool,
        status_code: int,
    ) -> None:
        if self._path is None:
            return
        with self._lock:
            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                write_header = not self._path.exists()
                with self._path.open("a", newline="", encoding="utf-8") as fh:
                    if write_header:
                        csv.writer(fh).writerow(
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
                self._initialized = True
            with self._path.open("a", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerow(
                    [
                        f"{time.time():.3f}",
                        channel,
                        tenant_id,
                        action,
                        f"{risk_score:.2f}",
                        f"{server_latency_ms:.3f}",
                        f"{client_latency_ms:.3f}",
                        int(degraded_mode),
                        int(replayed),
                        status_code,
                    ]
                )


class SharedStressContext:
    """Process-wide singleton initialized from STRESS_PLAN_PATH inside Locust."""

    _instance: SharedStressContext | None = None
    _lock = threading.Lock()

    def __init__(self, plan: RuntimePlan) -> None:
        self.plan = plan
        pop_cfg = plan.mix.population
        self.population = BankingPopulation(
            size=int(pop_cfg.get("customers", 50_000)),
            seed=int(pop_cfg.get("seed", 42)),
        )
        fraud_cfg = plan.mix.fraud
        self.fraud_ratio = (
            plan.fraud_ratio_override
            if plan.fraud_ratio_override is not None
            else float(fraud_cfg.get("global_ratio", 0.015))
        )
        self.fraud_gen = FraudPatternGenerator(
            patterns_cfg=plan.fraud_patterns,
            enabled_patterns=list(fraud_cfg.get("patterns", [])),
        )
        res_dir = Path(plan.results_dir)
        self.fraud_manifest = FraudManifestRecorder(res_dir / "fraud_manifest.jsonl")
        self.metrics_sink = RunMetricsSink(res_dir / "server_metrics.csv")
        self.idempotency_samples_path = res_dir / "idempotency_samples.jsonl"
        self._idem_lock = threading.Lock()
        self.tenants = plan.tenants
        tenant_cfg = plan.mix.tenants
        weights = tenant_cfg.get("weights")
        if weights and len(weights) == len(self.tenants):
            self.tenant_weights = [float(w) for w in weights]
        else:
            self.tenant_weights = [1.0] * len(self.tenants)

        # Compute per-user target throughput for open-arrival pacing
        target_tps = plan.target_tps_override or plan.level.target_tps
        users = max(1, plan.users_override or plan.level.users)
        self.per_user_rps = max(0.05, target_tps / users)

    @classmethod
    def get(cls) -> SharedStressContext:
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    plan_path = os.environ.get("STRESS_PLAN_PATH", "")
                    if not plan_path or not Path(plan_path).is_file():
                        raise RuntimeError("STRESS_PLAN_PATH environment variable must point to a valid plan JSON.")
                    plan = RuntimePlan.model_validate_json(Path(plan_path).read_text(encoding="utf-8"))
                    cls._instance = cls(plan)
        return cls._instance

    def pick_tenant(self, rng: random.Random) -> TenantCredential:
        if len(self.tenants) == 1:
            return self.tenants[0]
        return rng.choices(self.tenants, weights=self.tenant_weights, k=1)[0]

    def record_idempotency_check(self, *, tenant_id: str, key: str, replayed: bool, same_decision: bool) -> None:
        line = json.dumps(
            {
                "tenant_id": tenant_id,
                "idempotency_key": key,
                "replayed_header": replayed,
                "same_decision_id": same_decision,
            }
        ) + "\n"
        with self._idem_lock:
            self.idempotency_samples_path.parent.mkdir(parents=True, exist_ok=True)
            with self.idempotency_samples_path.open("a", encoding="utf-8") as fh:
                fh.write(line)


class BaseBankingUser(FastHttpUser):
    """Base Locust user with M2M auth headers, server-metric capture, and fraud execution."""

    abstract = True
    network_timeout = 15.0
    connection_timeout = 10.0

    def on_start(self) -> None:
        self.ctx = SharedStressContext.get()
        self.rng = random.Random(uuid4().int)
        # Dynamic open-arrival pacing per user (bind as method for Locust)
        self.wait_time = types.MethodType(constant_throughput(self.ctx.per_user_rps), self)

    def _m2m_headers(self, tenant: TenantCredential, *, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "X-Tenant-ID": tenant.tenant_id,
            "X-API-Key": tenant.api_key,
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        return headers

    def post_decision(
        self,
        *,
        endpoint: str,
        request_name: str,
        tenant: TenantCredential,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        idem = idempotency_key or f"st-{payload.get('event_id', uuid4())}"
        t0 = time.perf_counter()
        with self.client.post(
            endpoint,
            json=payload,
            headers=self._m2m_headers(tenant, idempotency_key=idem),
            name=request_name,
            catch_response=True,
        ) as resp:
            client_ms = (time.perf_counter() - t0) * 1000.0
            if resp.status_code not in (200, 201, 202):
                resp.failure(f"HTTP {resp.status_code}: {resp.text[:200]}")
                self.ctx.metrics_sink.record(
                    channel=request_name,
                    tenant_id=tenant.tenant_id,
                    action="ERROR",
                    risk_score=0.0,
                    server_latency_ms=0.0,
                    client_latency_ms=client_ms,
                    degraded_mode=False,
                    replayed=False,
                    status_code=resp.status_code,
                )
                return None

            try:
                body: dict[str, Any] = resp.json()
            except Exception as exc:
                resp.failure(f"Invalid JSON: {exc}")
                return None

            resp.success()
            replayed = resp.headers.get("X-Idempotent-Replay", "").lower() == "true"
            self.ctx.metrics_sink.record(
                channel=request_name,
                tenant_id=tenant.tenant_id,
                action=str(body.get("action", body.get("status", "OK"))),
                risk_score=float(body.get("risk_score", 0.0)),
                server_latency_ms=float(body.get("latency_ms", 0.0)),
                client_latency_ms=client_ms,
                degraded_mode=bool(body.get("degraded_mode", False)),
                replayed=replayed,
                status_code=resp.status_code,
            )
            return body

    @staticmethod
    def _extract_rule_ids(body: dict[str, Any] | None) -> list[str] | None:
        """Extract triggered rule IDs from decision API response if exposed; otherwise return None."""
        if not isinstance(body, dict):
            return None
        for key in ("rules_triggered", "matched_rules", "triggered_rules", "fired_rules", "rule_ids", "rules"):
            raw = body.get(key)
            if raw is None:
                continue
            if isinstance(raw, list):
                out: list[str] = []
                for item in raw:
                    if isinstance(item, str) and item:
                        out.append(item)
                    elif isinstance(item, dict):
                        rid = item.get("rule_id") or item.get("id") or item.get("name")
                        if rid:
                            out.append(str(rid))
                return out
        return None

    def maybe_run_fraud_sequence(
        self,
        *,
        channels: list[str] | tuple[str, ...] | None = None,
        preferred_patterns: list[str] | None = None,
    ) -> bool:
        """With probability fraud_ratio, execute a realistic multi-step fraud sequence."""
        if self.ctx.fraud_ratio <= 0 or self.rng.random() >= self.ctx.fraud_ratio:
            return False

        tenant = self.ctx.pick_tenant(self.rng)
        if channels is not None:
            available = self.ctx.fraud_gen.patterns_for_channels(channels)
            if not available:
                return False
            pattern = self.ctx.fraud_gen.pick_pattern(self.rng, allowed_patterns=available)
        elif preferred_patterns:
            enabled_set = set(self.ctx.fraud_gen._enabled)
            available = [p for p in preferred_patterns if p in enabled_set]
            pattern = (
                self.ctx.fraud_gen.pick_pattern(self.rng, allowed_patterns=available)
                if available
                else self.ctx.fraud_gen.pick_pattern(self.rng)
            )
        else:
            pattern = self.ctx.fraud_gen.pick_pattern(self.rng)

        steps = self.ctx.fraud_gen.generate_sequence(
            pattern=pattern,
            tenant_id=tenant.tenant_id,
            population=self.ctx.population,
            rng=self.rng,
        )
        detected_at_step: int | None = None
        for step in steps:
            if step.delay_before_s > 0:
                time.sleep(step.delay_before_s)
            body = self.post_decision(
                endpoint=step.endpoint,
                request_name=step.request_name,
                tenant=tenant,
                payload=step.payload,
            )
            if "event_id" not in step.payload:
                continue

            actual_action = str(body.get("action")) if isinstance(body, dict) and body.get("action") is not None else None
            actual_risk_score = (
                float(body.get("risk_score", 0.0))
                if isinstance(body, dict) and body.get("risk_score") is not None
                else None
            )
            actual_rule_ids = self._extract_rule_ids(body)

            is_async = step.eval_mode == "async_ack" or step.endpoint.endswith("/ingest-async")
            eval_mode = "async_ack" if is_async else "sync"
            response_status = (
                str(body.get("status"))
                if isinstance(body, dict) and body.get("status") is not None
                else None
            )
            is_neg = step.is_negative_control or (
                not step.track_as_fraud and step.expected_actions == ("APPROVE",)
            )
            if not is_async and not is_neg and actual_action is not None and actual_action in step.expected_actions:
                if detected_at_step is None:
                    detected_at_step = step.step_index

            eval_target = bool(step.track_as_fraud or is_neg)
            self.ctx.fraud_manifest.record(
                tenant_id=tenant.tenant_id,
                event_id=str(step.payload["event_id"]),
                pattern=step.pattern or pattern,
                expected_actions=step.expected_actions,
                actual_action=actual_action,
                risk_score=actual_risk_score,
                sequence_id=step.sequence_id,
                step_index=step.step_index,
                total_steps=step.total_steps,
                channel=step.channel or str(step.payload.get("channel") or ""),
                difficulty=step.difficulty,
                typology=step.typology,
                is_negative_control=is_neg,
                expected_rule_ids=step.expected_rule_ids,
                actual_rule_ids=actual_rule_ids,
                detected_at_step=detected_at_step if (not is_neg and not is_async) else None,
                eval_target=eval_target,
                eval_mode=eval_mode,
                response_status=response_status,
            )
        return True
