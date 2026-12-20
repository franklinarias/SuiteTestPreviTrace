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
