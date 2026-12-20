"""Unit tests for the declarative Fraud Scenario DSL (Phase 2)."""

from __future__ import annotations

import random
from datetime import datetime

import pytest
from pydantic import ValidationError

from stress.datagen.fraud import FraudPatternGenerator
from stress.datagen.population import BankingPopulation
from stress.safety import assert_payload_is_pci_safe
from stress.settings import load_fraud_patterns, validate_fraud_patterns_dict


def test_all_catalog_patterns_execute_via_dsl() -> None:
    patterns = load_fraud_patterns()
    assert len(patterns) >= 10
    gen = FraudPatternGenerator(patterns_cfg=patterns)
    pop = BankingPopulation(size=100, seed=42)
    rng = random.Random(42)
    tid = "00000000-0000-0000-0000-000000000011"

    for name, cfg in patterns.items():
        assert cfg.get("steps"), f"Pattern {name} must define declarative steps"
        steps = gen.generate_sequence(pattern=name, tenant_id=tid, population=pop, rng=rng)
        assert len(steps) >= 1
        for s in steps:
            assert s.sequence_id
            assert_payload_is_pci_safe(s.payload)


def test_dsl_repeat_occurred_at_shared_vars_and_normal_scores() -> None:
    raw = {
        "impossible_travel_test": {
            "description": "POS PA then US 10s later with normal scores",
            "typology": "geo_velocity",
            "channels": ["pos"],
            "difficulty": "stealth",
            "rule_family": "velocity_geo",
            "weight": 15,
            "is_negative_control": False,
            "expected_actions": ["REVIEW", "BLOCK"],
            "shared_vars": {"merchant_country_b": "US"},
            "steps": [
                {
                    "action": "card_auth",
                    "channel": "pos",
                    "country_code": "PA",
                    "amount": {"min": 40, "max": 120},
                    "external_scores": {"profile": "normal"},
                    "occurred_at_offset_s": 0,
                    "track": False,
                },
                {
                    "action": "card_auth",
                    "channel": "pos",
                    "country_code": "$merchant_country_b",
                    "amount": {"min": 80, "max": 250},
                    "external_scores": {"profile": "normal"},
                    "occurred_at_offset_s": 10,
                    "delay_s": 0.2,
                    "track": True,
                },
            ],
        },
        "repeat_burst_test": {
            "description": "Repeat with range and step offset",
            "typology": "structuring",
            "channels": ["ecom"],
            "difficulty": "evasive",
            "weight": 10,
            "steps": [
                {
                    "action": "card_auth",
                    "channel": "ecom",
                    "repeat": {"min": 3, "max": 5},
                    "amount": {"min": 1350, "max": 1490},
                    "occurred_at_offset_s": -600,
                    "occurred_at_step_s": 120,
                    "external_scores": {"profile": "normal"},
                    "track": "last",
                }
            ],
        },
    }
    validated = validate_fraud_patterns_dict(raw)
    gen = FraudPatternGenerator(patterns_cfg=validated)
    pop = BankingPopulation(size=100, seed=99)
    rng = random.Random(99)
    tid = "00000000-0000-0000-0000-000000000011"

    steps = gen.generate_sequence(pattern="impossible_travel_test", tenant_id=tid, population=pop, rng=rng)
    assert len(steps) == 2
    assert steps[0].payload["country_code"] == "PA"
    assert steps[1].payload["country_code"] == "US"
    assert steps[1].delay_before_s == 0.2
    assert steps[0].track_as_fraud is False and steps[1].track_as_fraud is True

    t0 = datetime.fromisoformat(steps[0].payload["occurred_at"])
    t1 = datetime.fromisoformat(steps[1].payload["occurred_at"])
    assert abs((t1 - t0).total_seconds() - 10.0) < 0.01

    # external_scores.profile=normal must NOT inflate vaa
    for s in steps:
        assert 5 <= s.payload["external_scores"]["vaa"] <= 25

    burst = gen.generate_sequence(pattern="repeat_burst_test", tenant_id=tid, population=pop, rng=rng)
    assert 3 <= len(burst) <= 5
    assert sum(1 for s in burst if s.track_as_fraud) == 1
    assert burst[-1].track_as_fraud is True
    bt0 = datetime.fromisoformat(burst[0].payload["occurred_at"])
    bt1 = datetime.fromisoformat(burst[1].payload["occurred_at"])
    assert abs((bt1 - bt0).total_seconds() - 120.0) < 0.01


def test_dsl_multi_customer_and_fan_out_scopes() -> None:
    raw = {
        "shared_dev_ring": {
            "description": "Multiple customers on same device",
            "typology": "graph",
            "channels": ["mobile_app"],
            "difficulty": "stealth",
            "actor_scope": "multi_customer_same_beneficiary",
            "steps": [
                {
                    "action": "digital_event",
                    "event_type": "a2a_transfer",
                    "channel": "mobile_app",
                    "repeat": 4,
                    "amount": {"min": 900, "max": 2400},
                    "external_scores": {"profile": "normal"},
                    "track": "all",
                }
            ],
        },
        "fan_out_test": {
            "description": "Single customer sending to distinct beneficiaries",
            "typology": "graph",
            "channels": ["mobile_app"],
            "difficulty": "stealth",
            "actor_scope": "fan_out_beneficiaries",
            "steps": [
                {
                    "action": "digital_event",
                    "event_type": "a2a_transfer",
                    "channel": "mobile_app",
                    "repeat": 5,
                    "amount": {"min": 500, "max": 1200},
                    "external_scores": {"profile": "normal"},
                    "track": "last",
                }
            ],
        },
    }
    validated = validate_fraud_patterns_dict(raw)
    gen = FraudPatternGenerator(patterns_cfg=validated)
    pop = BankingPopulation(size=500, seed=12)
    rng = random.Random(12)
    tid = "00000000-0000-0000-0000-000000000011"

    ring_steps = gen.generate_sequence(pattern="shared_dev_ring", tenant_id=tid, population=pop, rng=rng)
    assert len(ring_steps) == 4
    devices = {s.payload["device_id"] for s in ring_steps}
    accounts = {s.payload["beneficiary_account"] for s in ring_steps}
    customers = {s.payload["customer_id"] for s in ring_steps}
    assert len(devices) == 1
    assert len(accounts) == 1
    assert len(customers) >= 2

    fan_steps = gen.generate_sequence(pattern="fan_out_test", tenant_id=tid, population=pop, rng=rng)
    assert len(fan_steps) == 5
    assert len({s.payload["customer_id"] for s in fan_steps}) == 1
    assert len({s.payload["beneficiary_account"] for s in fan_steps}) == 5


def test_dsl_invalid_schema_rejected() -> None:
    with pytest.raises(ValidationError):
        validate_fraud_patterns_dict(
            {
                "bad_action": {
                    "description": "Invalid action",
                    "steps": [{"action": "nonexistent_action"}],
                }
            }
        )

    with pytest.raises(ValidationError):
        validate_fraud_patterns_dict(
            {
                "bad_difficulty": {
                    "description": "Invalid difficulty",
                    "difficulty": "impossible",
                    "steps": [{"action": "card_auth"}],
                }
            }
        )

    with pytest.raises(ValidationError):
        validate_fraud_patterns_dict(
            {
                "bad_weight": {
                    "description": "Zero weight",
                    "weight": 0,
                    "steps": [{"action": "card_auth"}],
                }
            }
        )


def test_phase3_catalog_scale_channels_and_benchmark_mix() -> None:
    from stress.settings import CONFIG_DIR, load_mix

    patterns = load_fraud_patterns()
    assert len(patterns) >= 34

    neg_controls = [name for name, cfg in patterns.items() if cfg.get("is_negative_control")]
    assert len(neg_controls) >= 4

    gen = FraudPatternGenerator(patterns_cfg=patterns)
    assert len(gen.patterns_for_channels(["pos", "ecom"])) >= 10
    assert len(gen.patterns_for_channels(["atm"])) >= 2
    assert len(gen.patterns_for_channels(["mobile_app", "web"])) >= 10
    assert len(gen.patterns_for_channels(["onboarding"])) >= 3
    assert len(gen.patterns_for_channels(["cdc"])) >= 1

    # Verify fraud_benchmark mix loads and every mix references only valid patterns
    bench = load_mix("fraud_benchmark")
    assert bench.name == "fraud_benchmark"
    assert len(bench.fraud.get("patterns", [])) >= 34

    for mix_file in sorted((CONFIG_DIR / "mixes").glob("*.yaml")):
        mix = load_mix(mix_file.stem)
        for pat in mix.fraud.get("patterns", []):
            assert pat in patterns, f"Mix {mix.name} references unknown pattern '{pat}'"


def test_rules_triggered_clean_control_ip_and_async_ack_validation(tmp_path: Path) -> None:
    from stress.actors.base import BaseBankingUser
    from stress.datagen.fraud import FraudManifestRecorder
    from stress.datagen.population import BankingPopulation
    from stress.validate import validate_fraud_detection

    # 1. rules_triggered key is extracted from API response
    body = {
        "action": "BLOCK",
        "risk_score": 90.0,
        "rules_triggered": [
            {"rule_id": "ECOM_BLOCKED_IP", "name": "ECOM desde IP en lista bloqueada", "weight": 90.0}
        ],
    }
    assert BaseBankingUser._extract_rule_ids(body) == ["ECOM_BLOCKED_IP"]

    # 2. ecom_high_value control step uses clean IP (not blocked 198.51.100.42)
    patterns = load_fraud_patterns()
    ctrl_step = patterns["ecom_high_value"]["steps"][0]
    assert ctrl_step["is_negative_control"] is True
    assert ctrl_step["ip_address"] != "198.51.100.42"

    # 3. cdc_delayed_burst sets eval_mode='async_ack'
    pop = BankingPopulation(size=50, seed=42)
    gen = FraudPatternGenerator(patterns_cfg=patterns)
    steps = gen.generate_sequence(
        pattern="cdc_delayed_burst",
        tenant_id="00000000-0000-0000-0000-000000000001",
        population=pop,
        rng=random.Random(7),
    )
    assert steps and all(s.eval_mode == "async_ack" for s in steps)

    # 4. validate_fraud_detection separates async_ack events from sync FN/Recall
    manifest = tmp_path / "fraud_manifest.jsonl"
    rec = FraudManifestRecorder(manifest)
    rec.record(
        tenant_id="t1",
        event_id="e-sync-tp",
        pattern="high_risk_mcc_and_ip",
        expected_actions=("BLOCK",),
        actual_action="BLOCK",
        risk_score=90.0,
        channel="ecom",
        difficulty="obvious",
        actual_rule_ids=["ECOM_BLOCKED_IP"],
        eval_target=True,
    )
    rec.record(
        tenant_id="t1",
        event_id="e-async",
        pattern="cdc_delayed_burst",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="APPROVE",
        risk_score=None,
        channel="cdc",
        difficulty="stealth",
        eval_mode="async_ack",
        response_status="accepted",
        eval_target=True,
    )
    res = validate_fraud_detection(tmp_path)
    assert res["confusion_matrix"] == {"tp": 1, "fp": 0, "tn": 0, "fn": 0}
    assert res["recall_pct"] == 100.0
    assert res["async_events"] == {
        "total": 1,
        "accepted": 1,
        "ack_rate_pct": 100.0,
        "by_pattern": {"cdc_delayed_burst": {"total": 1, "accepted": 1}},
    }


def test_rule_match_rate_excludes_negative_controls(tmp_path) -> None:
    from stress.actors.base import FraudManifestRecorder
    from stress.validate import validate_fraud_detection

    patterns = load_fraud_patterns()
    assert "ECOM_HIGH_VAL" in patterns["ecom_high_value"]["expected_rule_ids"]
    assert "DEMO_ATO_CHAIN" in patterns["ato_transfer"]["expected_rule_ids"]

    manifest = tmp_path / "fraud_manifest.jsonl"
    rec = FraudManifestRecorder(manifest)
    rec.record(
        tenant_id="t1",
        event_id="e-neg",
        pattern="ecom_high_value",
        expected_actions=("APPROVE",),
        actual_action="APPROVE",
        risk_score=0.0,
        channel="ecom",
        difficulty="obvious",
        is_negative_control=True,
        expected_rule_ids=["ECOM_HIGH_VAL"],
        actual_rule_ids=[],
        eval_target=True,
    )
    rec.record(
        tenant_id="t1",
        event_id="e-pos",
        pattern="ecom_high_value",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="BLOCK",
        risk_score=90.0,
        channel="ecom",
        difficulty="obvious",
        expected_rule_ids=["ECOM_HIGH_VAL"],
        actual_rule_ids=["ECOM_HIGH_VAL", "ECOM_BLOCKED_IP"],
        eval_target=True,
    )
    res = validate_fraud_detection(tmp_path)
    assert res["confusion_matrix"] == {"tp": 1, "fp": 0, "tn": 1, "fn": 0}
    assert res["rule_match_rate_pct"] == 100.0
