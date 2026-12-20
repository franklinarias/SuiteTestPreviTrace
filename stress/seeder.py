"""Idempotent seeder for stress QA tenants: users, M2M API keys, multi-channel JDM rules,
reference lists, dynamic segment tables, and optional TimescaleDB historical warmup.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import secrets
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg

from stress.datagen.distributions import sample_lognormal_amount
from stress.datagen.population import BankingPopulation
from stress.settings import KEYS_FILE, EnvironmentConfig, TenantCredential

DEFAULT_STRESS_TENANTS: tuple[str, ...] = (
    "00000000-0000-0000-0000-000000000011",
    "00000000-0000-0000-0000-000000000012",
    "00000000-0000-0000-0000-000000000013",
)

API_KEY_PREFIX_TAG = "pt_live_"


def _hash_api_key(raw_key: str, *, pepper: str) -> str:
    return hmac.new(pepper.encode("utf-8"), raw_key.encode("utf-8"), hashlib.sha256).hexdigest()


def _build_channel_jdm(channel: str) -> dict[str, Any]:
    """Build a realistic multi-rule GoRules JDM graph for a banking channel."""
    rules: list[dict[str, str]]
    if channel == "pos":
        rules = [
            {
                "_id": "r-pos-1",
                "in-amt": ">= 2500",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_POS_HIGH_AMT"',
                "out-name": '"POS Alto Monto (>= 2500 USD)"',
                "out-weight": "55",
                "out-action": '"CHALLENGE"',
            },
            {
                "_id": "r-pos-2",
                "in-amt": "",
                "in-vaa": ">= 80",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_POS_VAA"',
                "out-name": '"POS Visa VAA Alto (>= 80)"',
                "out-weight": "75",
                "out-action": '"REVIEW"',
            },
            {
                "_id": "r-pos-3",
                "in-amt": "",
                "in-vaa": "",
                "in-mcc": "true",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_POS_HR_MCC"',
                "out-name": '"POS MCC Alto Riesgo"',
                "out-weight": "65",
                "out-action": '"REVIEW"',
            },
        ]
    elif channel == "ecom":
        rules = [
            {
                "_id": "r-ec-1",
                "in-amt": ">= 1500",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_ECOM_HIGH_AMT"',
                "out-name": '"ECOM Alto Monto (>= 1500 USD)"',
                "out-weight": "60",
                "out-action": '"REVIEW"',
            },
            {
                "_id": "r-ec-2",
                "in-amt": "",
                "in-vaa": ">= 80",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_ECOM_VAA"',
                "out-name": '"ECOM VAA Critico (>= 80)"',
                "out-weight": "80",
                "out-action": '"CHALLENGE"',
            },
            {
                "_id": "r-ec-3",
                "in-amt": "",
                "in-vaa": "",
                "in-mcc": "true",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_ECOM_HR_MCC"',
                "out-name": '"ECOM MCC Alto Riesgo"',
                "out-weight": "75",
                "out-action": '"BLOCK"',
            },
            {
                "_id": "r-ec-4",
                "in-amt": "",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "true",
                "in-dev": "",
                "out-id": '"STRESS_ECOM_BLOCKED_IP"',
                "out-name": '"ECOM IP en Lista Negra"',
                "out-weight": "95",
                "out-action": '"BLOCK"',
            },
        ]
    elif channel in ("mobile_app", "web"):
        rules = [
            {
                "_id": "r-mob-1",
                "in-amt": ">= 5000",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_A2A_HIGH_AMT"',
                "out-name": '"Transferencia A2A Alto Monto (>= 5000 USD)"',
                "out-weight": "85",
                "out-action": '"BLOCK"',
            },
            {
                "_id": "r-mob-2",
                "in-amt": "",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": ">= 0.80",
                "out-id": '"STRESS_DEV_RISK"',
                "out-name": '"Dispositivo Emulador / Alto Riesgo"',
                "out-weight": "80",
                "out-action": '"REVIEW"',
            },
            {
                "_id": "r-mob-3",
                "in-amt": ">= 1500",
                "in-vaa": ">= 75",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_A2A_COMBO"',
                "out-name": '"Transferencia Riesgosa Combinada"',
                "out-weight": "70",
                "out-action": '"REVIEW"',
            },
        ]
    elif channel == "atm":
        rules = [
            {
                "_id": "r-atm-1",
                "in-amt": ">= 1000",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_ATM_HIGH_WD"',
                "out-name": '"Retiro ATM Alto Monto (>= 1000 USD)"',
                "out-weight": "65",
                "out-action": '"REVIEW"',
            },
            {
                "_id": "r-atm-2",
                "in-amt": "",
                "in-vaa": ">= 78",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_ATM_VAA"',
                "out-name": '"ATM Alerta VAA (>= 78)"',
                "out-weight": "75",
                "out-action": '"CHALLENGE"',
            },
        ]
    else:
        rules = [
            {
                "_id": "r-br-1",
                "in-amt": ">= 10000",
                "in-vaa": "",
                "in-mcc": "",
                "in-ip": "",
                "in-dev": "",
                "out-id": '"STRESS_BRANCH_AMT"',
                "out-name": '"Sucursal Alto Monto"',
                "out-weight": "60",
                "out-action": '"REVIEW"',
            },
        ]

    return {
        "nodes": [
            {"id": "input-1", "type": "inputNode", "name": "request", "position": {"x": 40, "y": 120}},
            {
                "id": "dt-1",
                "type": "decisionTableNode",
                "name": f"Stress Rules ({channel})",
                "position": {"x": 280, "y": 120},
                "content": {
                    "hitPolicy": "collect",
                    "executionMode": "single",
                    "inputs": [
                        {"id": "in-amt", "field": "amount", "name": "Monto USD"},
                        {"id": "in-vaa", "field": "external_scores.vaa", "name": "Visa VAA"},
                        {"id": "in-mcc", "field": "in_high_risk_mcc", "name": "High Risk MCC"},
                        {"id": "in-ip", "field": "in_blocked_ips", "name": "Blocked IP"},
                        {"id": "in-dev", "field": "server_device_risk", "name": "Device Risk"},
                    ],
                    "outputs": [
                        {"id": "out-id", "field": "rule_id", "name": "Rule ID"},
                        {"id": "out-name", "field": "name", "name": "Rule Name"},
                        {"id": "out-weight", "field": "weight", "name": "Weight"},
                        {"id": "out-action", "field": "action", "name": "Action"},
                    ],
                    "rules": rules,
                },
            },
            {"id": "output-1", "type": "outputNode", "name": "response", "position": {"x": 540, "y": 120}},
        ],
        "edges": [
            {"id": "e1", "sourceId": "input-1", "targetId": "dt-1"},
            {"id": "e2", "sourceId": "dt-1", "targetId": "output-1"},
        ],
    }


def _seed_users_via_previtrace_script(
    *,
    previtrace_repo: str,
    tenant_id: str,
    email_domain: str,
    password: str,
    api_key_name: str,
) -> None:
    """Invoke PreviTrace's own idempotent seed_qa_tenant.py so password hashes match exactly."""
    script = Path(previtrace_repo) / "scripts" / "seed_qa_tenant.py"
    if not script.is_file():
        raise FileNotFoundError(f"PreviTrace seed script not found at {script}")

    env = os.environ.copy()
    env.setdefault("POSTGRES_HOST", "localhost")
    env.setdefault("POSTGRES_PORT", "5439")
    env.setdefault("POSTGRES_DB", "previtrace")
    env.setdefault("POSTGRES_APP_USER", "previtrace_app")
    env.setdefault("POSTGRES_APP_PASSWORD", "previtrace_app_dev_only")
    env.setdefault("API_KEY_PEPPER", "dev-only-replace-with-api-key-pepper-at-least-32-bytes")
    env.setdefault("JWT_SECRET_KEY", "dev-only-replace-with-jwt-secret-at-least-32-bytes")
    env["QA_SEED_PASSWORD"] = password

    cmd = [
        "uv",
        "run",
        "python",
        str(script),
        "--tenant-id",
        tenant_id,
        "--email-domain",
        email_domain,
        "--api-key-name",
        api_key_name,
    ]
    res = subprocess.run(cmd, cwd=previtrace_repo, env=env, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(
            f"seed_qa_tenant.py failed for {tenant_id} (rc={res.returncode}):\n{res.stdout}\n{res.stderr}"
        )


async def _create_fresh_api_key(
    conn: asyncpg.Connection,
    *,
    tenant_id: UUID,
    name: str,
    pepper: str,
) -> str:
    """Revoke any prior stress key with the same name and create a fresh per-tenant M2M API key."""
    prefix = secrets.token_hex(4)
    secret_part = secrets.token_urlsafe(32)
    raw_key = f"{API_KEY_PREFIX_TAG}{prefix}_{secret_part}"
    key_hash = _hash_api_key(raw_key, pepper=pepper)
    key_id = uuid4()

    async with conn.transaction():
        await conn.execute("SELECT set_config('app.current_tenant_id', $1, true)", str(tenant_id))
        await conn.execute(
            """
            UPDATE auth.api_keys
            SET revoked_at = now()
            WHERE tenant_id = $1 AND name = $2 AND revoked_at IS NULL
            """,
            tenant_id,
            name,
        )
        await conn.execute(
            """
            INSERT INTO auth.api_keys (key_id, tenant_id, name, prefix, key_hash, scopes)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            key_id,
            tenant_id,
            name,
            prefix,
            key_hash,
            ["decisions:evaluate", "telemetry:write", "transfers:verify"],
        )
    return raw_key


async def _seed_rules_and_reference_lists(
    conn: asyncpg.Connection,
    *,
    tenant_id: UUID,
) -> dict[str, str]:
    """Publish stress JDM rules for all 6 channels and populate reference_lists + dynamic_tables."""
    published: dict[str, str] = {}
    async with conn.transaction():
        await conn.execute("SELECT set_config('app.current_tenant_id', $1, true)", str(tenant_id))

        author_id = await conn.fetchval(
            "SELECT user_id FROM auth.users WHERE tenant_id = $1 AND role = 'rule_author' LIMIT 1",
            tenant_id,
        )
        approver_id = await conn.fetchval(
            "SELECT user_id FROM auth.users WHERE tenant_id = $1 AND role = 'rule_approver' LIMIT 1",
            tenant_id,
        )
        if not author_id or not approver_id:
            raise RuntimeError(f"Missing rule_author or rule_approver for tenant {tenant_id}")

        for channel in ("pos", "ecom", "mobile_app", "web", "atm", "branch"):
            name = f"stress_{channel}_rules"
            jdm = _build_channel_jdm(channel)
            existing = await conn.fetchrow(
                """
                SELECT rule_set_id, version
                FROM rules.rule_sets
                WHERE tenant_id = $1 AND name = $2 AND channel = $3 AND status = 'published'
                ORDER BY version DESC
                LIMIT 1
                """,
                tenant_id,
                name,
                channel,
            )
            if existing is not None:
                published[channel] = str(existing["rule_set_id"])
                continue

            max_ver = await conn.fetchval(
                "SELECT COALESCE(MAX(version), 0) FROM rules.rule_sets WHERE tenant_id = $1 AND channel = $2",
                tenant_id,
                channel,
            )
            rule_set_id = uuid4()
            await conn.execute(
                """
                INSERT INTO rules.rule_sets (
                    rule_set_id, tenant_id, name, channel, version, status, jdm_graph, created_by
                ) VALUES ($1, $2, $3, $4, $5, 'draft', $6::jsonb, $7)
                """,
                rule_set_id,
                tenant_id,
                name,
                channel,
                int(max_ver) + 1,
                json.dumps(jdm),
                author_id,
            )
            await conn.execute(
                "UPDATE rules.rule_sets SET status = 'shadow' WHERE rule_set_id = $1",
                rule_set_id,
            )
            await conn.execute(
                """
                UPDATE rules.rule_sets
                SET status = 'published', approved_by = $2, published_at = now()
                WHERE rule_set_id = $1
                """,
                rule_set_id,
                approver_id,
            )
            published[channel] = str(rule_set_id)

        # Reference lists
        ref_entries = [
            ("mcc_high_risk", "7995"),
            ("mcc_high_risk", "6051"),
            ("mcc_high_risk", "5967"),
            ("blocked_ips", "198.51.100.66"),
            ("blocked_ips", "198.51.100.77"),
            ("blocked_ips", "203.0.113.99"),
            ("known_beneficiaries", "BANCO_GENERAL:04-01-99-123456-7"),
            ("known_beneficiaries", "BANISTMO:01-55-88-765432-1"),
        ]
        for list_name, val in ref_entries:
            await conn.execute(
                """
                INSERT INTO profiles.reference_lists (tenant_id, list_name, entry_value, metadata)
                VALUES ($1, $2, $3, '{"source":"stress_seeder"}'::jsonb)
                ON CONFLICT (tenant_id, list_name, entry_value) DO NOTHING
                """,
                tenant_id,
                list_name,
                val,
            )

        # Dynamic segment limits
        for seg, limit_usd in (("default", 3000), ("retail", 2500), ("pyme", 10000), ("premium", 15000)):
            await conn.execute(
                """
                INSERT INTO profiles.dynamic_tables (tenant_id, table_name, segment_key, parameters)
                VALUES ($1, 'channel_limits', $2, $3::jsonb)
                ON CONFLICT (tenant_id, table_name, segment_key)
                DO UPDATE SET parameters = EXCLUDED.parameters, updated_at = now()
                """,
                tenant_id,
                seg,
                json.dumps({"max_amount": limit_usd}),
            )

    return published


async def _seed_historical_events(
    admin_conn: asyncpg.Connection,
    *,
    tenant_id: UUID,
    count: int,
    days_back: int = 30,
    seed: int = 42,
) -> int:
    """Bulk-insert historical telemetry.events and refresh TimescaleDB CAGGs for Z-scores."""
    if count <= 0:
        return 0
    rng = random.Random(seed + int(tenant_id.int % 10000))
    pop = BankingPopulation(size=5000, seed=seed)
    now = datetime.now(UTC)

    records: list[tuple[Any, ...]] = []
    for _ in range(count):
        cust = pop.pick_customer(rng)
        offset_s = rng.uniform(3600, days_back * 86400)
        ts = now - timedelta(seconds=offset_s)
        amt = sample_lognormal_amount(rng, median=65.0, sigma=0.75)
        merch = pop.pick_merchant(rng, cust)
        records.append(
            (
                uuid4(),
                tenant_id,
                ts,
                "card_auth",
                "pos" if rng.random() < 0.7 else "ecom",
                cust.account_id,
                cust.customer_id,
                cust.card.pan_token,
                cust.card.pan_bin,
                cust.card.pan_last4,
                amt,
                "USD",
                merch.mcc,
                merch.merchant_id,
                None,
                None,
                None,
                cust.device_id,
                None,
                cust.ip_address,
                cust.country_code,
                json.dumps({"vaa": rng.randint(5, 35)}),
                json.dumps({"segment": cust.segment, "history_warmup": True}),
            )
        )

    await admin_conn.copy_records_to_table(
        "events",
        schema_name="telemetry",
        columns=[
            "event_id",
            "tenant_id",
            "occurred_at",
            "event_type",
            "channel",
            "account_id",
            "customer_id",
            "pan_token",
            "pan_bin",
            "pan_last4",
            "amount",
            "currency",
            "mcc",
            "merchant_id",
            "beneficiary_account",
            "beneficiary_name",
            "beneficiary_bank_code",
            "device_id",
            "session_id",
            "ip_address",
            "country_code",
            "external_scores",
            "metadata",
        ],
        records=records,
    )

    # Refresh CAGGs so customer profiles immediately reflect the seeded history
    for cagg in ("profiles.customer_hourly_stats", "profiles.customer_daily_stats"):
        try:
            await admin_conn.execute(
                f"CALL refresh_continuous_aggregate('{cagg}', now() - INTERVAL '{days_back + 1} days', now())"
            )
        except Exception:
            pass
    return len(records)


async def seed_stress_environment(
    *,
    env_cfg: EnvironmentConfig,
    tenant_ids: list[str] | None = None,
    history_events: int = 2000,
    email_domain: str = "stress.previtrace.local",
    analyst_password: str = "StressQA#2026!Secure",
    keys_file: Path = KEYS_FILE,
) -> list[TenantCredential]:
    """Seed one or more stress tenants and persist credentials to .stress_keys.json."""
    tids = tenant_ids or list(DEFAULT_STRESS_TENANTS)
    pepper = os.getenv("API_KEY_PEPPER", "dev-only-replace-with-api-key-pepper-at-least-32-bytes")

    app_conn = await asyncpg.connect(env_cfg.pg_app_dsn)
    admin_conn = await asyncpg.connect(env_cfg.pg_dsn)
    credentials: list[TenantCredential] = []

    try:
        for idx, tid_str in enumerate(tids):
            tenant_uuid = UUID(tid_str)
            domain = email_domain if idx == 0 else f"t{idx + 1}.{email_domain}"
            _seed_users_via_previtrace_script(
                previtrace_repo=env_cfg.previtrace_repo,
                tenant_id=tid_str,
                email_domain=domain,
                password=analyst_password,
                api_key_name="stress-suite-m2m",
            )
            raw_key = await _create_fresh_api_key(
                app_conn,
                tenant_id=tenant_uuid,
                name="stress-suite-m2m",
                pepper=pepper,
            )
            await _seed_rules_and_reference_lists(app_conn, tenant_id=tenant_uuid)
            if history_events > 0:
                await _seed_historical_events(
                    admin_conn,
                    tenant_id=tenant_uuid,
                    count=history_events,
                )
            credentials.append(
                TenantCredential(
                    tenant_id=tid_str,
                    api_key=raw_key,
                    analyst_email=f"analyst@{domain}",
                    analyst_password=analyst_password,
                )
            )
    finally:
        await app_conn.close()
        await admin_conn.close()

    keys_file.write_text(
        json.dumps(
            {
                "seeded_at": datetime.now(UTC).isoformat(),
                "tenants": [c.model_dump() for c in credentials],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return credentials


async def cleanup_stress_tenant(pg_dsn: str, tenant_id: str) -> dict[str, int]:
    """Delete telemetry/decisions/alerts for a dedicated stress tenant (never touches audit.logs)."""
    tid = UUID(tenant_id)
    conn = await asyncpg.connect(pg_dsn)
    deleted: dict[str, int] = {}
    try:
        for table in (
            "cases.alerts",
            "cases.decisions",
            "telemetry.device_sessions",
            "telemetry.events",
            "rules.shadow_evaluations",
        ):
            res = await conn.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tid)
            deleted[table] = int(str(res).split()[-1])
    finally:
        await conn.close()
    return deleted
