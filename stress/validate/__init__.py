"""Post-run correctness validators (idempotency, tenant isolation, fraud detection recall, data integrity)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg

from stress.settings import EnvironmentConfig, TenantCredential


async def validate_idempotency(
    results_dir: Path,
    pg_dsn: str,
    tenant_ids: list[str],
    *,
    validate_db: bool = True,
) -> dict[str, Any]:
    """Verify sampled replays returned X-Idempotent-Replay and (if DB accessible) no duplicate decisions exist."""
    samples_file = results_dir / "idempotency_samples.jsonl"
    total_samples = 0
    passed_samples = 0
    if samples_file.is_file():
        for line in samples_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            total_samples += 1
            if item.get("replayed_header") and item.get("same_decision_id"):
                passed_samples += 1

    dup_count = 0
    if validate_db and pg_dsn:
        conn = await asyncpg.connect(pg_dsn)
        try:
            uuids = [UUID(t) for t in tenant_ids]
            dup_rows = await conn.fetchval(
                """
                SELECT COUNT(*) FROM (
                    SELECT tenant_id, idempotency_key
                    FROM cases.decisions
                    WHERE tenant_id = ANY($1::uuid[])
                      AND idempotency_key IS NOT NULL
                    GROUP BY tenant_id, idempotency_key
                    HAVING COUNT(*) > 1
                ) sub
                """,
                uuids,
            )
            dup_count = int(dup_rows or 0)
        finally:
            await conn.close()

    passed = dup_count == 0 and (total_samples == 0 or passed_samples == total_samples)
    return {
        "check": "idempotency",
        "passed": passed,
        "sampled_replays": total_samples,
        "replays_matched": passed_samples,
        "duplicate_decisions_in_db": dup_count if (validate_db and pg_dsn) else None,
    }


async def validate_tenant_isolation(
    env_cfg: EnvironmentConfig,
    tenants: list[TenantCredential],
) -> dict[str, Any]:
    """Verify PostgreSQL RLS prevents cross-tenant reads for all stress tenants."""
    if len(tenants) < 2:
        return {"check": "tenant_isolation", "passed": True, "skipped": "single tenant run"}

    conn = await asyncpg.connect(env_cfg.pg_app_dsn)
    leaks = 0
    try:
        for t in tenants:
            tid = UUID(t.tenant_id)
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.current_tenant_id', $1, true)", str(tid))
                other_events = await conn.fetchval(
                    "SELECT COUNT(*) FROM telemetry.events WHERE tenant_id <> $1",
                    tid,
                )
                other_decisions = await conn.fetchval(
                    "SELECT COUNT(*) FROM cases.decisions WHERE tenant_id <> $1",
                    tid,
                )
                leaks += int(other_events or 0) + int(other_decisions or 0)
    finally:
        await conn.close()

    return {
        "check": "tenant_isolation",
        "passed": leaks == 0,
        "cross_tenant_rows_visible": leaks,
        "tenants_checked": len(tenants),
    }


def validate_fraud_detection(results_dir: Path) -> dict[str, Any]:
    """Compute recall per injected fraud pattern from fraud_manifest.jsonl."""
    manifest = results_dir / "fraud_manifest.jsonl"
    if not manifest.is_file():
        return {"check": "detection", "passed": True, "total_fraud_events": 0, "by_pattern": {}}

    per_pattern: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "detected": 0})
    total = 0
    detected = 0
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        pat = str(item.get("pattern", "unknown"))
        expected = set(item.get("expected_actions", ["REVIEW", "BLOCK", "CHALLENGE"]))
        actual = str(item.get("actual_action") or "")
        total += 1
        per_pattern[pat]["total"] += 1
        if actual in expected:
            detected += 1
            per_pattern[pat]["detected"] += 1

    summary = {
        pat: {
            "total": counts["total"],
            "detected": counts["detected"],
            "recall_pct": round(100.0 * counts["detected"] / max(1, counts["total"]), 2),
        }
        for pat, counts in per_pattern.items()
    }
    overall_recall = round(100.0 * detected / max(1, total), 2) if total > 0 else 100.0
    return {
        "check": "detection",
        "passed": total == 0 or overall_recall >= 50.0,
        "total_fraud_events": total,
        "detected_fraud_events": detected,
        "overall_recall_pct": overall_recall,
        "by_pattern": summary,
    }


async def validate_data_integrity(
    pg_dsn: str,
    tenant_ids: list[str],
    *,
    since_iso: str,
) -> dict[str, Any]:
    """Verify decisions persisted match events persisted since the start of the run."""
    since_dt = datetime.fromisoformat(since_iso)
    conn = await asyncpg.connect(pg_dsn)
    try:
        uuids = [UUID(t) for t in tenant_ids]
        events_cnt = await conn.fetchval(
            """
            SELECT COUNT(*) FROM telemetry.events
            WHERE tenant_id = ANY($1::uuid[])
              AND occurred_at >= $2
              AND (metadata->>'stress_suite')::boolean IS TRUE
            """,
            uuids,
            since_dt,
        )
        decisions_cnt = await conn.fetchval(
            """
            SELECT COUNT(*) FROM cases.decisions d
            JOIN telemetry.events e ON e.tenant_id = d.tenant_id AND e.event_id = d.event_id
            WHERE d.tenant_id = ANY($1::uuid[])
              AND e.occurred_at >= $2
              AND (e.metadata->>'stress_suite')::boolean IS TRUE
            """,
            uuids,
            since_dt,
        )
        pgmq_rows = await conn.fetch("SELECT queue_name, queue_length, oldest_msg_age_sec FROM pgmq.metrics_all()")
    finally:
        await conn.close()

    ev_n = int(events_cnt or 0)
    dec_n = int(decisions_cnt or 0)
    queues = {
        str(r["queue_name"]): {
            "queue_length": int(r["queue_length"] or 0),
            "oldest_msg_age_sec": int(r["oldest_msg_age_sec"] or 0),
        }
        for r in pgmq_rows
    }
    return {
        "check": "data_integrity",
        "passed": dec_n >= ev_n and (ev_n > 0 or dec_n == 0),
        "stress_events_persisted": ev_n,
        "stress_decisions_persisted": dec_n,
        "pgmq_end_state": queues,
    }


async def run_all_validators(
    *,
    checks: list[str],
    env_cfg: EnvironmentConfig,
    tenants: list[TenantCredential],
    results_dir: Path,
    run_started_iso: str,
) -> list[dict[str, Any]]:
    tids = [t.tenant_id for t in tenants]
    use_db = bool(env_cfg.validate_db and env_cfg.pg_dsn)
    results: list[dict[str, Any]] = []
    if "idempotency" in checks:
        results.append(await validate_idempotency(results_dir, env_cfg.pg_dsn, tids, validate_db=use_db))
    if "tenant_isolation" in checks:
        if use_db:
            results.append(await validate_tenant_isolation(env_cfg, tenants))
        else:
            results.append({"check": "tenant_isolation", "passed": True, "skipped": "remote HTTP-only mode"})
    if "detection" in checks:
        results.append(validate_fraud_detection(results_dir))
    if "data_integrity" in checks:
        if use_db:
            results.append(await validate_data_integrity(env_cfg.pg_dsn, tids, since_iso=run_started_iso))
        else:
            results.append({"check": "data_integrity", "passed": True, "skipped": "remote HTTP-only mode"})
    return results
