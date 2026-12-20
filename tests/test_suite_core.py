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

    # All 6 fraud patterns
    patterns = load_fraud_patterns()
    gen = FraudPatternGenerator(patterns_cfg=patterns)
    for pat_name in patterns:
        steps = gen.generate_sequence(pattern=pat_name, tenant_id=tid, population=pop, rng=rng)
        assert len(steps) >= 1
        assert any(s.track_as_fraud for s in steps)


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
