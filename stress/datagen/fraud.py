"""Fraud pattern generators with ground-truth manifest recording for post-run recall checks."""

from __future__ import annotations

import json
import random
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from stress.datagen.events import (
    build_atm_event,
    build_card_auth_event,
    build_device_session_payload,
    build_digital_event,
    build_verify_beneficiary_payload,
)
from stress.datagen.population import BankingPopulation


@dataclass(frozen=True)
class FraudStep:
    endpoint: str
    request_name: str
    payload: dict[str, Any]
    delay_before_s: float = 0.0
    track_as_fraud: bool = True
    pattern: str = ""
    expected_actions: tuple[str, ...] = ("REVIEW", "BLOCK", "CHALLENGE")


class FraudManifestRecorder:
    """Thread-safe JSONL writer recording ground-truth injected fraud event_ids."""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()

    def record(
        self,
        *,
        tenant_id: str,
        event_id: str,
        pattern: str,
        expected_actions: tuple[str, ...],
        actual_action: str | None = None,
        risk_score: float | None = None,
    ) -> None:
        if self._path is None:
            return
        entry = {
            "tenant_id": tenant_id,
            "event_id": event_id,
            "pattern": pattern,
            "expected_actions": list(expected_actions),
            "actual_action": actual_action,
            "risk_score": risk_score,
        }
        line = json.dumps(entry) + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)


class FraudPatternGenerator:
    """Builds multi-step realistic fraud sequences from fraud_patterns.yaml."""

    def __init__(
        self,
        *,
        patterns_cfg: dict[str, Any],
        enabled_patterns: list[str] | None = None,
    ) -> None:
        self._cfg = patterns_cfg
        names = enabled_patterns or list(patterns_cfg.keys())
        self._enabled = [n for n in names if n in patterns_cfg]
        self._weights = [float(patterns_cfg[n].get("weight", 10)) for n in self._enabled]

    def pick_pattern(self, rng: random.Random) -> str:
        if not self._enabled:
            return "high_risk_mcc_and_ip"
        return rng.choices(self._enabled, weights=self._weights, k=1)[0]

    def generate_sequence(
        self,
        *,
        pattern: str,
        tenant_id: str,
        population: BankingPopulation,
        rng: random.Random,
    ) -> list[FraudStep]:
        cfg = self._cfg.get(pattern, {})
        expected = tuple(cfg.get("expected_actions", ["REVIEW", "BLOCK", "CHALLENGE"]))
        customer = population.pick_customer(rng)

        if pattern == "card_testing":
            count = rng.randint(int(cfg.get("burst_count_min", 6)), int(cfg.get("burst_count_max", 10)))
            steps: list[FraudStep] = []
            for i in range(count):
                amt = round(rng.uniform(float(cfg.get("amount_min", 1.0)), float(cfg.get("amount_max", 5.0))), 2)
                vaa = rng.randint(int(cfg.get("vaa_min", 80)), int(cfg.get("vaa_max", 96)))
                ev = build_card_auth_event(
                    tenant_id=tenant_id,
                    customer=customer,
                    population=population,
                    channel="ecom",
                    rng=rng,
                    amount=amt,
                    is_fraud=True,
                    external_scores={"vaa": vaa, "mc_di": 840, "device_risk": 0.88},
                    extra_metadata={"burst_idx": i},
                )
                steps.append(
                    FraudStep(
                        endpoint="/v1/decisions/evaluate",
                        request_name="evaluate[ecom]",
                        payload=ev,
                        track_as_fraud=(i == count - 1),
                        pattern=pattern,
                        expected_actions=expected,
                    )
                )
            return steps

        if pattern == "atm_pin_bruteforce":
            fails = int(cfg.get("pin_fail_count", 3))
            steps = []
            for _ in range(fails):
                ev = build_atm_event(
                    tenant_id=tenant_id,
                    customer=customer,
                    rng=rng,
                    event_type="atm_pin_fail",
                )
                steps.append(
                    FraudStep(
                        endpoint="/v1/decisions/evaluate",
                        request_name="evaluate[atm]",
                        payload=ev,
                        track_as_fraud=False,
                        pattern=pattern,
                        expected_actions=expected,
                    )
                )
            amt = round(
                rng.uniform(
                    float(cfg.get("withdrawal_amount_min", 300.0)),
                    float(cfg.get("withdrawal_amount_max", 1500.0)),
                ),
                2,
            )
            wd = build_atm_event(
                tenant_id=tenant_id,
                customer=customer,
                rng=rng,
                event_type="card_auth",
                amount=amt,
            )
            steps.append(
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[atm]",
                    payload=wd,
                    delay_before_s=float(cfg.get("delay_before_withdrawal_s", 1.0)),
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                )
            )
            return steps

        if pattern == "ato_transfer":
            sess_id = f"sess-ato-{uuid4().hex[:12]}"
            rogue_dev = f"dev-emu-{uuid4().hex[:8]}"
            amt = round(rng.uniform(float(cfg.get("amount_min", 5200.0)), float(cfg.get("amount_max", 14500.0))), 2)
            bank, acct, name = population.pick_beneficiary(rng, force_mismatch=True)
            scores = {"vaa": rng.randint(85, 98), "device_risk": float(cfg.get("device_risk", 0.95))}
            return [
                FraudStep(
                    endpoint="/v1/telemetry/sessions",
                    request_name="telemetry_session",
                    payload=build_device_session_payload(
                        customer=customer,
                        rng=rng,
                        session_id=sess_id,
                        device_id=rogue_dev,
                        is_emulator=True,
                        is_rooted=True,
                    ),
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=expected,
                ),
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[login]",
                    payload=build_digital_event(
                        tenant_id=tenant_id,
                        customer=customer,
                        event_type="login",
                        channel="mobile_app",
                        rng=rng,
                        session_id=sess_id,
                        device_id=rogue_dev,
                        is_fraud=True,
                        external_scores=scores,
                    ),
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=expected,
                ),
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[login]",
                    payload=build_digital_event(
                        tenant_id=tenant_id,
                        customer=customer,
                        event_type="device_change",
                        channel="mobile_app",
                        rng=rng,
                        session_id=sess_id,
                        device_id=rogue_dev,
                        is_fraud=True,
                        external_scores=scores,
                    ),
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=expected,
                ),
                FraudStep(
                    endpoint="/v1/transfers/verify-beneficiary",
                    request_name="verify_beneficiary",
                    payload=build_verify_beneficiary_payload(
                        customer=customer,
                        bank_code=bank,
                        account=acct,
                        expected_name=name,
                        amount=amt,
                    ),
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=expected,
                ),
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[a2a]",
                    payload=build_digital_event(
                        tenant_id=tenant_id,
                        customer=customer,
                        event_type="a2a_transfer",
                        channel="mobile_app",
                        rng=rng,
                        session_id=sess_id,
                        device_id=rogue_dev,
                        amount=amt,
                        beneficiary=(bank, acct, name),
                        is_fraud=True,
                        external_scores=scores,
                        extra_metadata={"is_first_payment": True},
                    ),
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                ),
            ]

        if pattern == "mule_ring":
            ring_size = int(cfg.get("ring_size", 5))
            shared_device = f"dev-ring-{uuid4().hex[:8]}"
            mule_acct = f"MULE-ST-{uuid4().hex[:8]}"
            steps = []
            for _ in range(ring_size):
                c = population.pick_customer(rng)
                amt = round(
                    rng.uniform(float(cfg.get("amount_min", 1800.0)), float(cfg.get("amount_max", 6500.0))),
                    2,
                )
                ev = build_digital_event(
                    tenant_id=tenant_id,
                    customer=c,
                    event_type="a2a_transfer",
                    channel="mobile_app",
                    rng=rng,
                    device_id=shared_device,
                    amount=amt,
                    beneficiary=("BANISTMO", mule_acct, "Cuenta Receptora Anillo"),
                    is_fraud=True,
                    extra_metadata={"is_first_payment": True},
                )
                steps.append(
                    FraudStep(
                        endpoint="/v1/decisions/evaluate",
                        request_name="evaluate[a2a]",
                        payload=ev,
                        track_as_fraud=True,
                        pattern=pattern,
                        expected_actions=expected,
                    )
                )
            return steps

        if pattern == "velocity_burst":
            burst = int(cfg.get("burst_count", 6))
            steps = []
            for i in range(burst):
                amt = round(
                    rng.uniform(float(cfg.get("amount_min", 1600.0)), float(cfg.get("amount_max", 4200.0))),
                    2,
                )
                ev = build_card_auth_event(
                    tenant_id=tenant_id,
                    customer=customer,
                    population=population,
                    channel="ecom",
                    rng=rng,
                    amount=amt,
                    is_fraud=True,
                    external_scores={
                        "vaa": rng.randint(int(cfg.get("vaa_min", 82)), int(cfg.get("vaa_max", 95))),
                        "mc_di": 850,
                        "device_risk": 0.85,
                    },
                    extra_metadata={"velocity_seq": i},
                )
                steps.append(
                    FraudStep(
                        endpoint="/v1/decisions/evaluate",
                        request_name="evaluate[ecom]",
                        payload=ev,
                        track_as_fraud=(i == burst - 1),
                        pattern=pattern,
                        expected_actions=expected,
                    )
                )
            return steps

        if pattern == "ecom_high_value":
            # Escenario A: negative control (<1500 -> APPROVE) + high-value ECOM (>=1500 -> REVIEW)
            ctrl_amt = round(
                rng.uniform(float(cfg.get("control_amount_min", 45.0)), float(cfg.get("control_amount_max", 250.0))),
                2,
            )
            attack_amt = round(
                rng.uniform(float(cfg.get("amount_min", 1550.0)), float(cfg.get("amount_max", 4500.0))),
                2,
            )
            mcc = str(cfg.get("mcc", "5944"))
            country = str(cfg.get("country_code", "US"))
            ip = str(cfg.get("ip_address", "198.51.100.42"))
            ctrl_ev = build_card_auth_event(
                tenant_id=tenant_id,
                customer=customer,
                population=population,
                channel="ecom",
                rng=rng,
                amount=ctrl_amt,
                mcc=mcc,
                ip_address=ip,
                country_code="PA",
                is_fraud=False,
                extra_metadata={"scenario_ref": "A_control_negative"},
            )
            fraud_ev = build_card_auth_event(
                tenant_id=tenant_id,
                customer=customer,
                population=population,
                channel="ecom",
                rng=rng,
                amount=attack_amt,
                mcc=mcc,
                ip_address=ip,
                country_code=country,
                is_fraud=True,
                extra_metadata={"scenario_ref": "A_ecom_high_value"},
            )
            return [
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[ecom]",
                    payload=ctrl_ev,
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=("APPROVE",),
                ),
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[ecom]",
                    payload=fraud_ev,
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                ),
            ]

        if pattern == "a2a_high_value_mule":
            # Escenario B: mobile_app A2A >= $5000 towards DEMO-MULE-9900 -> BLOCK
            amt = round(
                rng.uniform(float(cfg.get("amount_min", 5200.0)), float(cfg.get("amount_max", 12000.0))),
                2,
            )
            ben = (
                str(cfg.get("beneficiary_bank_code", "001")),
                str(cfg.get("beneficiary_account", "DEMO-MULE-9900")),
                str(cfg.get("beneficiary_name", "Cuenta Mula Demo")),
            )
            ev = build_digital_event(
                tenant_id=tenant_id,
                customer=customer,
                event_type="a2a_transfer",
                channel="mobile_app",
                rng=rng,
                amount=amt,
                beneficiary=ben,
                is_fraud=True,
                extra_metadata={"is_first_payment": True, "scenario_ref": "B_a2a_high_value_mule"},
            )
            ev["ip_address"] = str(cfg.get("ip_address", "203.0.113.77"))
            ev["country_code"] = "PA"
            return [
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[a2a]",
                    payload=ev,
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                )
            ]

        if pattern == "cross_border_zscore":
            # Escenario C: 3 low-amount baseline txs with non-zero variance + international high-amount ECOM
            warmup_amounts = [float(a) for a in cfg.get("warmup_amounts", [40.0, 55.0, 70.0])]
            # Reuse a small pool of deterministic customers so CAGG accumulates non-zero variance
            z_customer = population.get_customer(rng.randint(0, 19))
            steps = []
            for idx, w_amt in enumerate(warmup_amounts):
                w_ev = build_card_auth_event(
                    tenant_id=tenant_id,
                    customer=z_customer,
                    population=population,
                    channel="ecom",
                    rng=rng,
                    amount=w_amt,
                    country_code="PA",
                    is_fraud=False,
                    extra_metadata={"scenario_ref": "C_zscore_warmup", "warmup_idx": idx},
                )
                steps.append(
                    FraudStep(
                        endpoint="/v1/decisions/evaluate",
                        request_name="evaluate[ecom]",
                        payload=w_ev,
                        track_as_fraud=False,
                        pattern=pattern,
                        expected_actions=("APPROVE",),
                    )
                )
            attack_amt = round(
                rng.uniform(float(cfg.get("attack_amount_min", 1800.0)), float(cfg.get("attack_amount_max", 3500.0))),
                2,
            )
            attack_ev = build_card_auth_event(
                tenant_id=tenant_id,
                customer=z_customer,
                population=population,
                channel="ecom",
                rng=rng,
                amount=attack_amt,
                country_code=str(cfg.get("country_code", "US")),
                is_fraud=True,
                extra_metadata={"scenario_ref": "C_cross_border_zscore"},
            )
            steps.append(
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[ecom]",
                    payload=attack_ev,
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                )
            )
            return steps

        if pattern == "native_signals_attack":
            # Escenario D: register emulator/rooted device session + high-risk MCC + blocked IP
            sess_id = f"sess-nat-{uuid4().hex[:12]}"
            rogue_dev = f"dev-emu-{uuid4().hex[:8]}"
            mccs = cfg.get("mccs", ["7995", "6051"])
            ips = cfg.get("blocked_ips", ["198.51.100.42", "203.0.113.77"])
            amt = round(
                rng.uniform(float(cfg.get("amount_min", 1650.0)), float(cfg.get("amount_max", 4800.0))),
                2,
            )
            sess_payload = build_device_session_payload(
                customer=customer,
                rng=rng,
                session_id=sess_id,
                device_id=rogue_dev,
                is_emulator=True,
                is_rooted=True,
            )
            ev = build_card_auth_event(
                tenant_id=tenant_id,
                customer=customer,
                population=population,
                channel="ecom",
                rng=rng,
                amount=amt,
                mcc=rng.choice(mccs),
                ip_address=rng.choice(ips),
                country_code="US",
                is_fraud=True,
                external_scores={"vaa": 91, "mc_di": 880, "device_risk": 0.94},
                extra_metadata={"scenario_ref": "D_native_signals"},
            )
            ev["session_id"] = sess_id
            ev["device_id"] = rogue_dev
            return [
                FraudStep(
                    endpoint="/v1/telemetry/sessions",
                    request_name="telemetry_session",
                    payload=sess_payload,
                    track_as_fraud=False,
                    pattern=pattern,
                    expected_actions=expected,
                ),
                FraudStep(
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[ecom]",
                    payload=ev,
                    track_as_fraud=True,
                    pattern=pattern,
                    expected_actions=expected,
                ),
            ]

        # Default: high_risk_mcc_and_ip
        mccs = cfg.get("mccs", ["7995", "6051"])
        ips = cfg.get("blocked_ips", ["198.51.100.66", "198.51.100.77"])
        amt = round(rng.uniform(float(cfg.get("amount_min", 1800.0)), float(cfg.get("amount_max", 5000.0))), 2)
        ev = build_card_auth_event(
            tenant_id=tenant_id,
            customer=customer,
            population=population,
            channel="ecom",
            rng=rng,
            amount=amt,
            mcc=rng.choice(mccs),
            ip_address=rng.choice(ips),
            is_fraud=True,
            external_scores={"vaa": 92, "mc_di": 890, "device_risk": 0.90},
        )
        return [
            FraudStep(
                endpoint="/v1/decisions/evaluate",
                request_name="evaluate[ecom]",
                payload=ev,
                track_as_fraud=True,
                pattern="high_risk_mcc_and_ip",
                expected_actions=expected,
            )
        ]
