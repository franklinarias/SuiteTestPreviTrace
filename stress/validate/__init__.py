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


DEFAULT_DIFFICULTY_SLAS: dict[str, dict[str, Any]] = {
    "obvious": {"min_recall_pct": 95.0, "enforced": True},
    "stealth": {"min_recall_pct": 75.0, "enforced": True},
    "evasive": {"min_recall_pct": 50.0, "enforced": False},
    "negative_control": {"max_fpr_pct": 2.0, "enforced": True},
}


def validate_fraud_detection(
    results_dir: Path,
    *,
    difficulty_slas: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute confusion matrix, recall/precision/FPR/F1, rule match rate, and difficulty SLAs from fraud_manifest.jsonl."""
    manifest = results_dir / "fraud_manifest.jsonl"
    if not manifest.is_file():
        return {
            "check": "detection",
            "passed": True,
            "total_fraud_events": 0,
            "detected_fraud_events": 0,
            "total_negative_controls": 0,
            "overall_recall_pct": 100.0,
            "confusion_matrix": {"tp": 0, "fp": 0, "tn": 0, "fn": 0},
            "precision_pct": 100.0,
            "recall_pct": 100.0,
            "fpr_pct": None,
            "f1_pct": 100.0,
            "rule_match_rate_pct": None,
            "by_pattern": {},
            "by_channel": {},
            "by_difficulty": {},
            "sla_results": {},
            "async_events": {"total": 0, "accepted": 0, "ack_rate_pct": None, "by_pattern": {}},
        }

    slas = difficulty_slas or DEFAULT_DIFFICULTY_SLAS

    def _bucket() -> dict[str, Any]:
        return {
            "total": 0,
            "detected": 0,
            "tp": 0,
            "fp": 0,
            "tn": 0,
            "fn": 0,
            "rule_checked": 0,
            "rule_matched": 0,
            "detected_steps": [],
            "is_negative_control": False,
            "difficulty": "",
            "channel": "",
            "typology": "",
        }

    per_pattern: dict[str, dict[str, Any]] = defaultdict(_bucket)
    per_channel: dict[str, dict[str, Any]] = defaultdict(_bucket)
    per_difficulty: dict[str, dict[str, Any]] = defaultdict(_bucket)

    tp = fp = tn = fn = 0
    rule_checked_total = 0
    rule_matched_total = 0
    has_difficulty_metadata = False
    async_total = 0
    async_accepted = 0
    async_by_pattern: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "accepted": 0})

    for line in manifest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        # Skip non-target intermediate sequence steps (legacy manifests without eval_target default to True)
        if item.get("eval_target", True) is False:
            continue

        pat = str(item.get("pattern", "unknown"))
        if item.get("eval_mode") == "async_ack":
            async_total += 1
            async_by_pattern[pat]["total"] += 1
            resp_status = str(item.get("response_status") or "").lower()
            is_accepted = resp_status in ("accepted", "duplicate_ignored") or (
                not resp_status and item.get("actual_action") is not None
            )
            if is_accepted:
                async_accepted += 1
                async_by_pattern[pat]["accepted"] += 1
            continue
        expected = set(item.get("expected_actions", ["REVIEW", "BLOCK", "CHALLENGE"]))
        actual = str(item.get("actual_action") or "")
        is_neg = bool(item.get("is_negative_control", False)) or (expected == {"APPROVE"})
        channel = str(item.get("channel") or "unknown")
        typology = str(item.get("typology") or "")
        raw_diff = item.get("difficulty")
        if raw_diff:
            has_difficulty_metadata = True
            difficulty = "negative_control" if is_neg else str(raw_diff)
        else:
            difficulty = "negative_control" if is_neg else "legacy"

        is_hit = actual in expected
        if is_neg:
            if is_hit:
                tn += 1
            else:
                fp += 1
        else:
            if is_hit:
                tp += 1
            else:
                fn += 1

        exp_rules = [str(r) for r in (item.get("expected_rule_ids") or []) if r]
        act_rules = item.get("actual_rule_ids")
        rule_checked = bool(not is_neg and exp_rules and isinstance(act_rules, list))
        rule_matched = bool(rule_checked and set(exp_rules).intersection(str(r) for r in act_rules))
        if rule_checked:
            rule_checked_total += 1
            if rule_matched:
                rule_matched_total += 1

        det_step = item.get("detected_at_step")
        for bucket in (per_pattern[pat], per_channel[channel], per_difficulty[difficulty]):
            bucket["total"] += 1
            if is_neg:
                if is_hit:
                    bucket["tn"] += 1
                    bucket["detected"] += 1
                else:
                    bucket["fp"] += 1
            else:
                if is_hit:
                    bucket["tp"] += 1
                    bucket["detected"] += 1
                else:
                    bucket["fn"] += 1
            if rule_checked:
                bucket["rule_checked"] += 1
                if rule_matched:
                    bucket["rule_matched"] += 1
            if not is_neg and isinstance(det_step, (int, float)):
                bucket["detected_steps"].append(float(det_step))

        pb = per_pattern[pat]
        if is_neg and pb["tp"] == 0 and pb["fn"] == 0:
            pb["is_negative_control"] = True
        else:
            pb["is_negative_control"] = False
        if not pb["difficulty"] or pb["difficulty"] == "negative_control":
            pb["difficulty"] = difficulty
        if not pb["channel"] or pb["channel"] == "unknown":
            pb["channel"] = channel
        if typology and not pb["typology"]:
            pb["typology"] = typology

    def _summarize_bucket(b: dict[str, Any], *, include_meta: bool = False) -> dict[str, Any]:
        pos_total = b["tp"] + b["fn"]
        neg_total = b["tn"] + b["fp"]
        recall = round(100.0 * b["tp"] / pos_total, 2) if pos_total > 0 else (
            round(100.0 * b["tn"] / neg_total, 2) if neg_total > 0 else 100.0
        )
        fpr = round(100.0 * b["fp"] / neg_total, 2) if neg_total > 0 else None
        rm_rate = (
            round(100.0 * b["rule_matched"] / b["rule_checked"], 2)
            if b["rule_checked"] > 0
            else None
        )
        avg_step = (
            round(sum(b["detected_steps"]) / len(b["detected_steps"]), 2)
            if b["detected_steps"]
            else None
        )
        out: dict[str, Any] = {
            "total": pos_total if pos_total > 0 else b["total"],
            "detected": b["tp"] if pos_total > 0 else b["detected"],
            "recall_pct": recall,
            "tp": b["tp"],
            "fp": b["fp"],
            "tn": b["tn"],
            "fn": b["fn"],
            "fpr_pct": fpr,
            "rule_match_rate_pct": rm_rate,
            "avg_detected_at_step": avg_step,
        }
        if include_meta:
            out["is_negative_control"] = b["is_negative_control"]
            out["difficulty"] = b["difficulty"]
            out["channel"] = b["channel"]
            out["typology"] = b["typology"]
        return out

    by_pattern = {pat: _summarize_bucket(b, include_meta=True) for pat, b in per_pattern.items()}
    by_channel = {ch: _summarize_bucket(b) for ch, b in per_channel.items()}
    by_difficulty: dict[str, dict[str, Any]] = {}
    sla_results: dict[str, dict[str, Any]] = {}

    for diff, b in per_difficulty.items():
        summary_b = _summarize_bucket(b)
        sla_cfg = slas.get(diff)
        if sla_cfg is not None:
            enforced = bool(sla_cfg.get("enforced", True))
            if "max_fpr_pct" in sla_cfg:
                target = float(sla_cfg["max_fpr_pct"])
                actual_val = summary_b["fpr_pct"] if summary_b["fpr_pct"] is not None else 0.0
                sla_ok = actual_val <= target
                sla_results[diff] = {
                    "metric": "fpr_pct",
                    "target_max_pct": target,
                    "actual_pct": actual_val,
                    "enforced": enforced,
                    "passed": sla_ok,
                }
            else:
                target = float(sla_cfg.get("min_recall_pct", 50.0))
                actual_val = summary_b["recall_pct"]
                sla_ok = actual_val >= target
                sla_results[diff] = {
                    "metric": "recall_pct",
                    "target_min_pct": target,
                    "actual_pct": actual_val,
                    "enforced": enforced,
                    "passed": sla_ok,
                }
            summary_b["sla_passed"] = sla_ok
            summary_b["sla_enforced"] = enforced
        by_difficulty[diff] = summary_b

    total_pos = tp + fn
    total_neg = tn + fp
    total_all = total_pos + total_neg

    recall_pct = round(100.0 * tp / total_pos, 2) if total_pos > 0 else 100.0
    precision_pct = round(100.0 * tp / (tp + fp), 2) if (tp + fp) > 0 else (100.0 if total_pos == 0 else 0.0)
    fpr_pct = round(100.0 * fp / total_neg, 2) if total_neg > 0 else None
    f1_pct = (
        round(2.0 * precision_pct * recall_pct / (precision_pct + recall_pct), 2)
        if (precision_pct + recall_pct) > 0
        else 0.0
    )
    rule_match_rate = (
        round(100.0 * rule_matched_total / rule_checked_total, 2)
        if rule_checked_total > 0
        else None
    )

    if total_all == 0:
        passed = True
    elif has_difficulty_metadata and sla_results:
        passed = all(r["passed"] for r in sla_results.values() if r["enforced"])
    else:
        passed = total_pos == 0 or recall_pct >= 50.0

    return {
        "check": "detection",
        "passed": passed,
        "total_fraud_events": total_pos,
        "detected_fraud_events": tp,
        "total_negative_controls": total_neg,
        "total_events": total_all,
        "overall_recall_pct": recall_pct,
        "confusion_matrix": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
        "precision_pct": precision_pct,
        "recall_pct": recall_pct,
        "fpr_pct": fpr_pct,
        "f1_pct": f1_pct,
        "rule_match_rate_pct": rule_match_rate,
        "by_pattern": by_pattern,
        "by_channel": by_channel,
        "by_difficulty": by_difficulty,
        "sla_results": sla_results,
        "async_events": {
            "total": async_total,
            "accepted": async_accepted,
            "ack_rate_pct": round(100.0 * async_accepted / async_total, 2) if async_total > 0 else None,
            "by_pattern": dict(async_by_pattern),
        },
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
