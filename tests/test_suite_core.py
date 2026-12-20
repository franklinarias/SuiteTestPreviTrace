"""Unit tests for the PreviTrace stress testing suite (config, datagen, PCI safety, shapes, SLOs)."""

from __future__ import annotations

import csv
import json
import random
from pathlib import Path

import pytest

from stress.datagen.cards import TEST_BINS, generate_test_pan, is_valid_luhn, make_synthetic_card
from stress.datagen.events import (
    build_atm_event,
    build_card_auth_event,
    build_device_session_payload,
    build_digital_event,
    build_onboarding_event,
    build_verify_beneficiary_payload,
)
from stress.datagen.fraud import FraudPatternGenerator
from stress.datagen.population import BankingPopulation
from stress.report.compare import compare_runs
from stress.report.html_report import render_html_report
from stress.report.slo_evaluator import evaluate_run
from stress.safety import SafetyViolationError, assert_payload_is_pci_safe, assert_target_is_safe
from stress.settings import (
    RuntimePlan,
    TenantCredential,
    load_environment,
    load_fraud_patterns,
    load_levels,
    load_mix,
    load_scenarios,
    load_slos,
    resolve_scenario,
)
from stress.shapes.profiles import compute_shape_target


def test_config_catalog_loads_cleanly() -> None:
    levels = load_levels()
    assert "L0" in levels and "L3" in levels and "L7" in levels
    assert levels["L3"].target_tps == 30.0

    slos = load_slos()
    assert set(slos.keys()) == {"strict", "pilot", "dev"}
    assert slos["strict"].channels["evaluate[pos]"].p99_ms == 100.0

    scenarios = load_scenarios()
    assert len(scenarios) >= 17
    assert resolve_scenario("S04").id == "S04"
    assert resolve_scenario("S18").id == "S18"

    for mix_name in (
        "retail_normal",
        "quincena",
        "black_friday",
        "ataque_masivo",
        "cdc_backfill",
        "multi_tenant_noisy",
        "pos_only",
    ):
        mix = load_mix(mix_name)
        assert mix.name == mix_name


def test_synthetic_cards_luhn_and_test_bins() -> None:
    rng = random.Random(123)
    for _ in range(50):
        pan = generate_test_pan(rng)
        assert len(pan) == 16
        assert pan[:6] in TEST_BINS
        assert is_valid_luhn(pan)
    card = make_synthetic_card(rng)
    assert card.pan_bin == card.pan[:6]
    assert card.pan_last4 == card.pan[-4:]
    assert card.pan_token.startswith("tok_stress_")

    with pytest.raises(ValueError):
        generate_test_pan(rng, bin_prefix="453999")


def test_safety_guards() -> None:
    assert_target_is_safe("http://127.0.0.1:8000")
    assert_target_is_safe("http://localhost:8010")

    with pytest.raises(SafetyViolationError):
        assert_target_is_safe("https://api.prod-bank.com")

    tid = "00000000-0000-0000-0000-000000000011"
    assert_target_is_safe("https://qa.bank.local", allow_prod=True, confirm_tenant=tid, tenant_ids=[tid])

    with pytest.raises(SafetyViolationError):
        assert_payload_is_pci_safe({"event_id": "1", "cvv": "123"})

    with pytest.raises(SafetyViolationError):
        assert_payload_is_pci_safe({"event_id": "1", "pan": "4111111111111111"}, allow_pan=False)

    assert_payload_is_pci_safe({"event_id": "1", "pan": "4111111111111111"}, allow_pan=True)


def test_event_factories_and_fraud_patterns() -> None:
    rng = random.Random(42)
    pop = BankingPopulation(size=200, seed=42)
    cust = pop.pick_customer(rng)
    tid = "00000000-0000-0000-0000-000000000011"

    pos = build_card_auth_event(tenant_id=tid, customer=cust, population=pop, channel="pos", rng=rng)
    assert_payload_is_pci_safe(pos)
    assert pos["event_type"] == "card_auth" and pos["channel"] == "pos"

    edge = build_card_auth_event(
        tenant_id=tid, customer=cust, population=pop, channel="ecom", rng=rng, edge_raw_pan=True
    )
    assert_payload_is_pci_safe(edge, allow_pan=True)
    assert is_valid_luhn(edge["pan"])

    atm = build_atm_event(tenant_id=tid, customer=cust, rng=rng, event_type="atm_pin_fail")
    assert atm["channel"] == "atm" and atm["event_type"] == "atm_pin_fail"

    sess = build_device_session_payload(customer=cust, rng=rng)
    assert sess["session_id"].startswith("sess-")

    ver = build_verify_beneficiary_payload(
        customer=cust, bank_code="BANCO_GENERAL", account="04-01-99-123456-7", expected_name="Maria", amount=50.0
    )
    assert ver["amount"] == 50.0

    a2a = build_digital_event(
        tenant_id=tid,
        customer=cust,
        event_type="a2a_transfer",
        channel="mobile_app",
        rng=rng,
        beneficiary=("BANISTMO", "01-55-88-765432-1", "Test"),
    )
    assert a2a["beneficiary_bank_code"] == "BANISTMO"

    onb = build_onboarding_event(tenant_id=tid, customer=cust, rng=rng)
    assert onb["event_type"] == "onboarding"

    # All catalog fraud & negative-control patterns
    patterns = load_fraud_patterns()
    gen = FraudPatternGenerator(patterns_cfg=patterns)
    for pat_name in patterns:
        steps = gen.generate_sequence(pattern=pat_name, tenant_id=tid, population=pop, rng=rng)
        assert len(steps) >= 1
        assert any(s.track_as_fraud or s.is_negative_control for s in steps)


def test_load_shapes_and_breakpoint_autostop() -> None:
    env = load_environment("local")
    levels = load_levels()
    slos = load_slos()
    mix = load_mix("retail_normal")
    patterns = load_fraud_patterns()
    creds = [TenantCredential(tenant_id="00000000-0000-0000-0000-000000000011", api_key="pt_live_x_y")]

    for sc_id in ("S01", "S04", "S05", "S06", "S07", "S08"):
        sc = resolve_scenario(sc_id)
        plan = RuntimePlan(
            run_id="test",
            scenario=sc,
            env=env,
            mix=mix,
            level=levels[sc.level],
            levels=levels,
            slo=slos["strict"],
            fraud_patterns=patterns,
            tenants=creds,
            results_dir="/tmp/test-run",
        )
        res = compute_shape_target(plan, 5.0, per_user_rps=0.6)
        assert res is not None and res[0] >= 1

    # Breakpoint auto-stop when error rate exceeds threshold
    bp_sc = resolve_scenario("S06")
    bp_plan = RuntimePlan(
        run_id="bp",
        scenario=bp_sc,
        env=env,
        mix=mix,
        level=levels["L3"],
        levels=levels,
        slo=slos["strict"],
        fraud_patterns=patterns,
        tenants=creds,
        results_dir="/tmp/test-bp",
    )
    assert (
        compute_shape_target(
            bp_plan, 30.0, per_user_rps=1.0, current_error_rate=0.10, current_p99_ms=200.0, total_requests=100
        )
        is None
    )


def test_slo_evaluator_html_and_compare(tmp_path: Path) -> None:
    env = load_environment("local")
    levels = load_levels()
    slos = load_slos()
    mix = load_mix("retail_normal")
    sc = resolve_scenario("S04")
    plan = RuntimePlan(
        run_id="run_a",
        scenario=sc,
        env=env,
        mix=mix,
        level=levels["L3"],
        levels=levels,
        slo=slos["strict"],
        fraud_patterns={},
        tenants=[TenantCredential(tenant_id="00000000-0000-0000-0000-000000000011", api_key="k")],
        results_dir=str(tmp_path),
    )

    with (tmp_path / "locust_stats.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Type", "Name", "Request Count", "Failure Count", "50%", "95%", "99%", "Max Response Time", "Requests/s"])
        w.writerow(["POST", "evaluate[pos]", "100", "0", "15", "45", "80", "95", "20.0"])
        w.writerow(["", "Aggregated", "100", "0", "15", "45", "80", "95", "20.0"])

    summary = evaluate_run(plan=plan, results_dir=tmp_path, validators=[{"check": "idempotency", "passed": True}])
    assert summary["overall_passed"] is True

    html_path = render_html_report(summary, tmp_path / "report.html")
    assert html_path.is_file() and "PASS" in html_path.read_text(encoding="utf-8")

    # Compare against a slower run
    run_b = tmp_path / "run_b"
    run_b.mkdir()
    s2 = json.loads(json.dumps(summary))
    s2["run_id"] = "run_b"
    s2["channels"][0]["p99_ms"] = 120.0
    (run_b / "summary.json").write_text(json.dumps(s2), encoding="utf-8")
    diff = compare_runs(tmp_path, run_b)
    assert diff["channels"][0]["delta_p99_ms"] == 40.0


def test_web_ui_endpoints() -> None:
    from fastapi.testclient import TestClient

    from stress.web import create_web_app

    client = TestClient(create_web_app())

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "PreviTrace Stress Suite" in r_root.text

    r_cat = client.get("/api/catalog")
    assert r_cat.status_code == 200
    cat = r_cat.json()
    assert "demo" in cat["environments"] and "local" in cat["environments"]
    assert "L3" in cat["levels"]
    assert len(cat["scenarios"]) >= 19

    r_cfgs = client.get("/api/configs")
    assert r_cfgs.status_code == 200
    assert "levels.yaml" in r_cfgs.json()

    r_read = client.get("/api/configs/levels.yaml")
    assert r_read.status_code == 200
    assert "target_tps" in r_read.json()["content"]

    # Path traversal blocked
    r_bad = client.get("/api/configs/../pyproject.toml")
    assert r_bad.status_code in (400, 404)

    # Invalid YAML rejected
    r_inv = client.put("/api/configs/levels.yaml", json={"content": "not: [valid: yaml"})
    assert r_inv.status_code == 422

    r_active = client.get("/api/runs/active")
    assert r_active.status_code == 200
    assert r_active.json()["status"] == "idle"


def test_phase1_occurred_at_override_and_ato_steps() -> None:
    rng = random.Random(7)
    pop = BankingPopulation(size=50, seed=7)
    cust = pop.pick_customer(rng)
    tid = "00000000-0000-0000-0000-000000000011"
    fixed_ts = "2026-12-20T03:15:00+00:00"

    card_ev = build_card_auth_event(
        tenant_id=tid, customer=cust, population=pop, channel="pos", rng=rng, occurred_at=fixed_ts
    )
    assert card_ev["occurred_at"] == fixed_ts

    atm_ev = build_atm_event(
        tenant_id=tid,
        customer=cust,
        rng=rng,
        event_type="atm_pin_fail",
        occurred_at=fixed_ts,
        is_fraud=False,
        external_scores={"vaa": 12, "mc_di": 80, "device_risk": 0.1},
    )
    assert atm_ev["occurred_at"] == fixed_ts
    assert atm_ev["external_scores"]["vaa"] == 12

    dig_ev = build_digital_event(
        tenant_id=tid, customer=cust, event_type="login", channel="mobile_app", rng=rng, occurred_at=fixed_ts
    )
    assert dig_ev["occurred_at"] == fixed_ts

    onb_ev = build_onboarding_event(
        tenant_id=tid,
        customer=cust,
        rng=rng,
        occurred_at=fixed_ts,
        is_fraud=True,
        external_scores={"vaa": 90, "mc_di": 850, "device_risk": 0.9},
    )
    assert onb_ev["occurred_at"] == fixed_ts
    assert onb_ev["external_scores"]["vaa"] == 90

    # ato_transfer includes all 4 digital evaluation steps: login -> device_change -> sensitive_data_change -> a2a_transfer
    patterns = load_fraud_patterns()
    gen = FraudPatternGenerator(patterns_cfg=patterns)
    steps = gen.generate_sequence(pattern="ato_transfer", tenant_id=tid, population=pop, rng=rng)
    ev_types = [s.payload.get("event_type") for s in steps if "event_type" in s.payload]
    assert ev_types == ["login", "device_change", "sensitive_data_change", "a2a_transfer"]
    assert all(s.sequence_id for s in steps)
    assert [s.step_index for s in steps] == list(range(len(steps)))
    assert all(s.total_steps == len(steps) for s in steps)


def test_phase1_manifest_negative_controls_and_confusion_matrix(tmp_path: Path) -> None:
    from stress.datagen.fraud import FraudManifestRecorder
    from stress.validate import validate_fraud_detection

    manifest_path = tmp_path / "fraud_manifest.jsonl"
    rec = FraudManifestRecorder(manifest_path)

    # 1. Obvious fraud TP (with rule match)
    rec.record(
        tenant_id="t1",
        event_id="e1",
        pattern="ecom_high_value",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="REVIEW",
        risk_score=85.0,
        sequence_id="seq-1",
        step_index=1,
        total_steps=2,
        channel="ecom",
        difficulty="obvious",
        typology="amount",
        is_negative_control=False,
        expected_rule_ids=("R_ECOM_1500",),
        actual_rule_ids=["R_ECOM_1500"],
        detected_at_step=1,
        eval_target=True,
    )
    # 2. Negative control TN
    rec.record(
        tenant_id="t1",
        event_id="e2",
        pattern="ecom_high_value",
        expected_actions=("APPROVE",),
        actual_action="APPROVE",
        risk_score=5.0,
        sequence_id="seq-1",
        step_index=0,
        total_steps=2,
        channel="ecom",
        difficulty="negative_control",
        typology="negative_control",
        is_negative_control=True,
        eval_target=True,
    )
    # 3. Stealth fraud FN
    rec.record(
        tenant_id="t1",
        event_id="e3",
        pattern="impossible_travel_card",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="APPROVE",
        risk_score=10.0,
        sequence_id="seq-2",
        step_index=1,
        total_steps=2,
        channel="pos",
        difficulty="stealth",
        typology="geo_velocity",
        is_negative_control=False,
        expected_rule_ids=("R_GEO",),
        actual_rule_ids=[],
        detected_at_step=None,
        eval_target=True,
    )
    # 4. Non-target intermediate sequence step (should not affect confusion matrix)
    rec.record(
        tenant_id="t1",
        event_id="e4",
        pattern="impossible_travel_card",
        expected_actions=("REVIEW", "BLOCK"),
        actual_action="APPROVE",
        risk_score=4.0,
        sequence_id="seq-2",
        step_index=0,
        total_steps=2,
        channel="pos",
        difficulty="stealth",
        typology="geo_velocity",
        is_negative_control=False,
        eval_target=False,
    )

    res = validate_fraud_detection(tmp_path)
    assert res["confusion_matrix"] == {"tp": 1, "fp": 0, "tn": 1, "fn": 1}
    assert res["total_fraud_events"] == 2
    assert res["detected_fraud_events"] == 1
    assert res["total_negative_controls"] == 1
    assert res["precision_pct"] == 100.0
    assert res["recall_pct"] == 50.0
    assert res["fpr_pct"] == 0.0
    assert res["rule_match_rate_pct"] == 50.0
    assert res["by_pattern"]["ecom_high_value"]["avg_detected_at_step"] == 1.0
    assert "ecom" in res["by_channel"] and "pos" in res["by_channel"]
    assert res["by_difficulty"]["obvious"]["sla_passed"] is True
    assert res["by_difficulty"]["stealth"]["sla_passed"] is False
    assert res["by_difficulty"]["negative_control"]["sla_passed"] is True
    assert res["passed"] is False  # stealth SLA enforced and failed

    # Legacy manifest without difficulty/is_negative_control remains backward-compatible
    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    (legacy_dir / "fraud_manifest.jsonl").write_text(
        json.dumps(
            {
                "tenant_id": "t1",
                "event_id": "leg-1",
                "pattern": "card_testing",
                "expected_actions": ["REVIEW", "BLOCK"],
                "actual_action": "BLOCK",
                "risk_score": 90.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    leg_res = validate_fraud_detection(legacy_dir)
    assert leg_res["passed"] is True
    assert leg_res["overall_recall_pct"] == 100.0
    assert leg_res["rule_match_rate_pct"] is None
    assert leg_res["fpr_pct"] is None
