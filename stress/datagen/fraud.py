"""Fraud pattern generators with ground-truth manifest recording for post-run recall checks."""

from __future__ import annotations

import json
import random
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from stress.datagen.events import (
    build_atm_event,
    build_card_auth_event,
    build_device_session_payload,
    build_digital_event,
    build_onboarding_event,
    build_verify_beneficiary_payload,
)
from stress.datagen.population import BankingPopulation, SyntheticCustomer


@dataclass(frozen=True)
class FraudStep:
    endpoint: str
    request_name: str
    payload: dict[str, Any]
    delay_before_s: float = 0.0
    track_as_fraud: bool = True
    pattern: str = ""
    expected_actions: tuple[str, ...] = ("REVIEW", "BLOCK", "CHALLENGE")
    sequence_id: str = ""
    step_index: int = 0
    total_steps: int = 1
    channel: str = ""
    difficulty: str = "obvious"
    typology: str = ""
    is_negative_control: bool = False
    expected_rule_ids: tuple[str, ...] = ()
    eval_mode: str = "sync"


class FraudManifestRecorder:
    """Thread-safe JSONL writer recording ground-truth injected fraud & negative-control event_ids."""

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
        sequence_id: str = "",
        step_index: int = 0,
        total_steps: int = 1,
        channel: str = "",
        difficulty: str = "obvious",
        typology: str = "",
        is_negative_control: bool = False,
        expected_rule_ids: tuple[str, ...] | list[str] = (),
        actual_rule_ids: list[str] | None = None,
        detected_at_step: int | None = None,
        eval_target: bool = True,
        eval_mode: str = "sync",
        response_status: str | None = None,
    ) -> None:
        if self._path is None:
            return
        entry: dict[str, Any] = {
            "tenant_id": tenant_id,
            "event_id": event_id,
            "pattern": pattern,
            "sequence_id": sequence_id,
            "step_index": step_index,
            "total_steps": total_steps,
            "channel": channel,
            "difficulty": "negative_control" if is_negative_control else difficulty,
            "typology": typology,
            "is_negative_control": bool(is_negative_control),
            "expected_actions": list(expected_actions),
            "expected_rule_ids": list(expected_rule_ids),
            "actual_action": actual_action,
            "actual_risk_score": risk_score,
            "risk_score": risk_score,
            "actual_rule_ids": actual_rule_ids,
            "detected_at_step": detected_at_step,
            "eval_target": bool(eval_target),
            "eval_mode": eval_mode,
            "response_status": response_status,
        }
        line = json.dumps(entry) + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)


def _finalize_steps(
    steps: list[FraudStep],
    *,
    pattern: str,
    cfg: dict[str, Any],
    sequence_id: str | None = None,
) -> list[FraudStep]:
    """Attach sequence_id, step_index, total_steps, channel, difficulty, typology, and expected_rule_ids."""
    seq_id = sequence_id or f"seq-{uuid4().hex[:12]}"
    total = len(steps)
    pat_difficulty = str(cfg.get("difficulty", "obvious"))
    pat_typology = str(cfg.get("typology", ""))
    pat_is_neg = bool(cfg.get("is_negative_control", False))
    pat_rule_ids = tuple(str(r) for r in cfg.get("expected_rule_ids", []) or [])
    finalized: list[FraudStep] = []
    for idx, step in enumerate(steps):
        is_neg = step.is_negative_control or pat_is_neg or (
            not step.track_as_fraud and step.expected_actions == ("APPROVE",)
        )
        ch = step.channel or str(step.payload.get("channel") or "")
        diff = "negative_control" if is_neg else (step.difficulty if step.difficulty != "obvious" else pat_difficulty)
        finalized.append(
            FraudStep(
                endpoint=step.endpoint,
                request_name=step.request_name,
                payload=step.payload,
                delay_before_s=step.delay_before_s,
                track_as_fraud=step.track_as_fraud,
                pattern=step.pattern or pattern,
                expected_actions=step.expected_actions,
                sequence_id=step.sequence_id or seq_id,
                step_index=idx,
                total_steps=total,
                channel=ch,
                difficulty=diff,
                typology=step.typology or pat_typology,
                is_negative_control=is_neg,
                expected_rule_ids=step.expected_rule_ids or pat_rule_ids,
                eval_mode=step.eval_mode,
            )
        )
    return finalized


def _resolve_var(val: Any, vars_ctx: dict[str, Any]) -> Any:
    if isinstance(val, str) and val.startswith("$"):
        key = val[1:]
        return vars_ctx.get(key, val)
    return val


def _resolve_scores(
    spec: dict[str, Any] | None,
    rng: random.Random,
    *,
    is_fraud: bool,
) -> dict[str, Any] | None:
    if spec is None:
        return None
    profile = str(spec.get("profile", "custom")).lower()
    if profile == "normal":
        return {
            "vaa": rng.randint(int(spec.get("vaa_min", 5)), int(spec.get("vaa_max", 25))),
            "mc_di": rng.randint(int(spec.get("mc_di_min", 30)), int(spec.get("mc_di_max", 180))),
            "device_risk": round(
                rng.uniform(float(spec.get("device_risk_min", 0.05)), float(spec.get("device_risk_max", 0.25))), 2
            ),
        }
    if profile == "high":
        return {
            "vaa": rng.randint(int(spec.get("vaa_min", 80)), int(spec.get("vaa_max", 96))),
            "mc_di": int(spec.get("mc_di", rng.randint(780, 960))),
            "device_risk": round(float(spec.get("device_risk", rng.uniform(0.82, 0.96))), 2),
        }
    # custom profile
    out: dict[str, Any] = {}
    if "vaa" in spec:
        out["vaa"] = int(spec["vaa"])
    elif "vaa_min" in spec or "vaa_max" in spec:
        out["vaa"] = rng.randint(int(spec.get("vaa_min", 10)), int(spec.get("vaa_max", 90)))
    if "mc_di" in spec:
        out["mc_di"] = int(spec["mc_di"])
    if "device_risk" in spec:
        out["device_risk"] = float(spec["device_risk"])
    return out or None


def _resolve_amount(
    spec: Any,
    rng: random.Random,
    iter_idx: int,
) -> float | None:
    if spec is None:
        return None
    if isinstance(spec, (int, float)):
        return round(float(spec), 2)
    if isinstance(spec, list) and spec:
        return round(float(spec[iter_idx % len(spec)]), 2)
    if isinstance(spec, dict):
        lo = float(spec.get("min", 10.0))
        hi = float(spec.get("max", lo))
        return round(rng.uniform(lo, hi), 2)
    return None


def _resolve_repeat(step_spec: dict[str, Any], rng: random.Random) -> int:
    rep = step_spec.get("repeat", 1)
    if isinstance(rep, dict):
        return max(1, rng.randint(int(rep.get("min", 1)), int(rep.get("max", 1))))
    if isinstance(rep, int) and rep > 1:
        return rep
    amt = step_spec.get("amount")
    if isinstance(amt, list) and len(amt) > 1 and rep == 1:
        return len(amt)
    dmccs = step_spec.get("distinct_mccs")
    if isinstance(dmccs, list) and len(dmccs) > 1 and rep == 1:
        return len(dmccs)
    return max(1, int(rep))


def _resolve_occurred_at(
    step_spec: dict[str, Any],
    base_time: datetime,
    iter_idx: int,
    rng: random.Random,
) -> str | None:
    local_hour_spec = step_spec.get("occurred_at_local_hour")
    offset_s = step_spec.get("occurred_at_offset_s")
    step_s = float(step_spec.get("occurred_at_step_s", 0) or 0)
    if local_hour_spec is None and offset_s is None and step_s == 0:
        return None
    ts = base_time
    if local_hour_spec is not None:
        if isinstance(local_hour_spec, dict):
            local_hr = rng.randint(int(local_hour_spec.get("min", 2)), int(local_hour_spec.get("max", 4)))
        elif isinstance(local_hour_spec, list) and local_hour_spec:
            local_hr = int(rng.choice(local_hour_spec))
        else:
            local_hr = int(local_hour_spec)
        # Panama local time is UTC-5
        utc_hr = (local_hr + 5) % 24
        ts = ts.replace(hour=utc_hr, minute=rng.randint(0, 59), second=rng.randint(0, 59), microsecond=0)
    total_offset = float(offset_s or 0) + iter_idx * step_s
    if total_offset:
        ts = ts + timedelta(seconds=total_offset)
    return ts.isoformat()


def _pick_customer_for_segment(
    population: BankingPopulation,
    rng: random.Random,
    *,
    segment: str | None = None,
    pool_max: int | None = None,
) -> SyntheticCustomer:
    if pool_max is not None and pool_max > 0:
        return population.get_customer(rng.randint(0, max(0, pool_max - 1)))
    if segment:
        for _ in range(40):
            cand = population.pick_customer(rng)
            if cand.segment == segment:
                return cand
    return population.pick_customer(rng)


class FraudPatternGenerator:
    """Builds multi-step realistic fraud sequences from declarative fraud_patterns.yaml."""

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

    def patterns_for_channels(self, channels: list[str] | tuple[str, ...]) -> list[str]:
        """Return enabled pattern names whose configured channels intersect `channels`."""
        wanted = set(channels)
        matched: list[str] = []
        for name in self._enabled:
            pat_channels = set(self._cfg.get(name, {}).get("channels") or [])
            if pat_channels and pat_channels.intersection(wanted):
                matched.append(name)
        return matched

    def pick_pattern(self, rng: random.Random, *, allowed_patterns: list[str] | None = None) -> str:
        if allowed_patterns:
            pool = [p for p in allowed_patterns if p in self._cfg]
            if pool:
                weights = [float(self._cfg[p].get("weight", 10)) for p in pool]
                return rng.choices(pool, weights=weights, k=1)[0]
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
        if cfg.get("steps"):
            steps = self._execute_dsl_steps(
                pattern=pattern,
                cfg=cfg,
                tenant_id=tenant_id,
                population=population,
                rng=rng,
            )
        else:
            steps = self._generate_raw_sequence(
                pattern=pattern,
                cfg=cfg,
                tenant_id=tenant_id,
                population=population,
                rng=rng,
            )
        return _finalize_steps(steps, pattern=pattern, cfg=cfg)

    def _execute_dsl_steps(
        self,
        *,
        pattern: str,
        cfg: dict[str, Any],
        tenant_id: str,
        population: BankingPopulation,
        rng: random.Random,
    ) -> list[FraudStep]:
        pat_expected = tuple(cfg.get("expected_actions", ["REVIEW", "BLOCK", "CHALLENGE"]))
        pat_is_neg = bool(cfg.get("is_negative_control", False))
        actor_scope = str(cfg.get("actor_scope", "single_customer"))
        base_time = datetime.now(UTC)

        # Pick primary customer (honoring optional pool_max or customer_segment from first step or pattern)
        first_step = cfg["steps"][0] if cfg.get("steps") else {}
        primary_customer = _pick_customer_for_segment(
            population,
            rng,
            segment=first_step.get("customer_segment") or cfg.get("customer_segment"),
            pool_max=first_step.get("customer_pool_max") or cfg.get("customer_pool_max"),
        )

        # Initialize shared variables context
        ben_bank, ben_acct, ben_name = population.pick_beneficiary(rng, force_mismatch=False)
        vars_ctx: dict[str, Any] = {
            "session_id": f"sess-{pattern[:10]}-{uuid4().hex[:10]}",
            "device_id": f"dev-{pattern[:10]}-{uuid4().hex[:8]}",
            "mule_account": f"MULE-ST-{uuid4().hex[:8]}",
            "mule_bank": "BANISTMO",
            "mule_name": "Cuenta Receptora Sintetica",
            "ip_address": f"198.51.100.{rng.randint(10, 250)}",
            "new_customer_id": f"CUST-NEW-{uuid4().hex[:8]}",
            "new_account_id": f"ACCT-NEW-{uuid4().hex[:8]}",
            "pan_bin": primary_customer.card.pan_bin,
            "customer_id": primary_customer.customer_id,
            "account_id": primary_customer.account_id,
            "customer_device_id": primary_customer.device_id,
            "customer_ip": primary_customer.ip_address,
            "beneficiary_bank": ben_bank,
            "beneficiary_account": ben_acct,
            "beneficiary_name": ben_name,
        }
        for k, v in (cfg.get("shared_vars") or {}).items():
            if isinstance(v, str) and v.startswith("$uuid_"):
                prefix = v[6:] or k
                vars_ctx[k] = f"{prefix}-{uuid4().hex[:10]}"
            else:
                vars_ctx[k] = v

        steps_out: list[FraudStep] = []
        last_amount: float | None = None

        for step_spec in cfg["steps"]:
            action = str(step_spec["action"])
            repeat_n = _resolve_repeat(step_spec, rng)
            step_is_neg = bool(step_spec.get("is_negative_control", False)) or pat_is_neg
            step_expected = tuple(
                step_spec["expected_actions"]
                if step_spec.get("expected_actions") is not None
                else (("APPROVE",) if step_is_neg else pat_expected)
            )
            step_rule_ids = tuple(str(r) for r in (step_spec.get("expected_rule_ids") or []))
            track_mode = step_spec.get("track", True)
            delay_s = float(step_spec.get("delay_s", 0.0) or 0.0)
            distinct_mccs = step_spec.get("distinct_mccs")

            for i in range(repeat_n):
                # Determine tracking for this iteration
                if track_mode == "last":
                    track_flag = (i == repeat_n - 1) and not step_is_neg
                elif track_mode == "all":
                    track_flag = not step_is_neg
                elif track_mode == "none" or track_mode is False:
                    track_flag = False
                else:
                    track_flag = not step_is_neg

                # Select customer according to actor_scope / step flags
                use_new_cust = bool(step_spec.get("new_customer_per_iteration", False)) or (
                    actor_scope in ("multi_customer_same_device", "multi_customer_same_beneficiary")
                    and repeat_n > 1
                )
                if use_new_cust:
                    cust = _pick_customer_for_segment(
                        population,
                        rng,
                        segment=step_spec.get("customer_segment"),
                        pool_max=step_spec.get("customer_pool_max"),
                    )
                else:
                    cust = primary_customer

                # Resolve common fields
                amt = _resolve_amount(step_spec.get("amount"), rng, i)
                if amt is not None:
                    last_amount = amt
                occ_at = _resolve_occurred_at(step_spec, base_time, i, rng)
                country = _resolve_var(step_spec.get("country_code"), vars_ctx)

                raw_ip = step_spec.get("ip_address")
                if isinstance(raw_ip, list) and raw_ip:
                    ip_addr = str(_resolve_var(rng.choice(raw_ip), vars_ctx))
                elif raw_ip is not None:
                    ip_addr = str(_resolve_var(raw_ip, vars_ctx))
                else:
                    ip_addr = None

                dev_id = _resolve_var(step_spec.get("device_id"), vars_ctx)
                sess_id = _resolve_var(step_spec.get("session_id"), vars_ctx)
                if step_spec.get("rotate_device_ip"):
                    dev_id = f"dev-rot-{uuid4().hex[:8]}"
                    sess_id = f"sess-rot-{uuid4().hex[:10]}"
                    ip_addr = f"203.0.113.{rng.randint(10, 250)}"
                elif dev_id is None and actor_scope in ("multi_customer_same_device", "multi_customer_same_beneficiary"):
                    dev_id = str(vars_ctx["device_id"])

                is_fraud_flag = not step_is_neg
                scores = _resolve_scores(step_spec.get("external_scores"), rng, is_fraud=is_fraud_flag)
                extra_meta = dict(step_spec.get("extra_metadata") or {})
                if repeat_n > 1:
                    extra_meta.setdefault("seq_iter", i)

                # Build payload per primitive action
                if action in ("card_auth", "cdc_ingest"):
                    ch = str(step_spec.get("channel") or "ecom")
                    raw_mcc = step_spec.get("mcc")
                    if distinct_mccs and len(distinct_mccs) > 0:
                        mcc_val: str | None = str(distinct_mccs[i % len(distinct_mccs)])
                    elif isinstance(raw_mcc, list) and raw_mcc:
                        mcc_val = str(rng.choice(raw_mcc))
                    elif raw_mcc is not None:
                        mcc_val = str(_resolve_var(raw_mcc, vars_ctx))
                    else:
                        mcc_val = None

                    merch_id = _resolve_var(step_spec.get("merchant_id"), vars_ctx)
                    if step_spec.get("distinct_merchants") and not merch_id:
                        merch_id = f"MERCH-CLONE-{i:02d}-{uuid4().hex[:6]}"

                    pan_bin_val = _resolve_var(step_spec.get("pan_bin"), vars_ctx)
                    pan_last4_val: str | None = None
                    pan_token_val: str | None = None
                    if step_spec.get("pan_last4_seq"):
                        base_last4 = 1000 + (i % 8999)
                        pan_last4_val = f"{base_last4:04d}"
                        pan_bin_val = str(pan_bin_val or cust.card.pan_bin)
                        pan_token_val = f"tok_stress_enum_{pan_bin_val}_{pan_last4_val}_{uuid4().hex[:6]}"

                    if action == "cdc_ingest":
                        extra_meta.setdefault("source", "debezium_cdc_sim")
                    payload = build_card_auth_event(
                        tenant_id=tenant_id,
                        customer=cust,
                        population=population,
                        channel=ch,
                        rng=rng,
                        amount=amt,
                        mcc=mcc_val,
                        merchant_id=merch_id,
                        device_id=dev_id,
                        session_id=sess_id,
                        ip_address=ip_addr,
                        country_code=country,
                        occurred_at=occ_at,
                        is_fraud=is_fraud_flag,
                        external_scores=scores,
                        extra_metadata=extra_meta,
                        pan_token=pan_token_val,
                        pan_bin=str(pan_bin_val) if pan_bin_val else None,
                        pan_last4=pan_last4_val,
                    )
                    endpoint = "/v1/decisions/ingest-async" if action == "cdc_ingest" else "/v1/decisions/evaluate"
                    req_name = "ingest_async[cdc]" if action == "cdc_ingest" else f"evaluate[{ch}]"
                    step_eval_mode = "async_ack" if action == "cdc_ingest" else "sync"
                    steps_out.append(
                        FraudStep(
                            endpoint=endpoint,
                            request_name=req_name,
                            payload=payload,
                            delay_before_s=delay_s if i == 0 else delay_s,
                            track_as_fraud=track_flag,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel="cdc" if action == "cdc_ingest" else ch,
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                            eval_mode=step_eval_mode,
                        )
                    )
                    # Optional intentional duplicate for cdc_ingest
                    dup_ratio = float(step_spec.get("duplicate_ratio", 0.0) or 0.0)
                    if action == "cdc_ingest" and dup_ratio > 0 and rng.random() < dup_ratio:
                        steps_out.append(
                            FraudStep(
                                endpoint=endpoint,
                                request_name=req_name,
                                payload=dict(payload),
                                delay_before_s=0.0,
                                track_as_fraud=False,
                                pattern=pattern,
                                expected_actions=step_expected,
                                channel="cdc",
                                is_negative_control=False,
                                expected_rule_ids=step_rule_ids,
                                eval_mode="async_ack",
                            )
                        )

                elif action == "atm_event":
                    ev_type = str(step_spec.get("event_type") or "card_auth")
                    merch_id = _resolve_var(step_spec.get("merchant_id"), vars_ctx)
                    payload = build_atm_event(
                        tenant_id=tenant_id,
                        customer=cust,
                        rng=rng,
                        event_type=ev_type,
                        amount=amt,
                        occurred_at=occ_at,
                        country_code=country,
                        merchant_id=merch_id,
                        is_fraud=is_fraud_flag if scores is None and step_spec.get("external_scores") is not None else False,
                        external_scores=scores,
                        extra_metadata=extra_meta,
                    )
                    steps_out.append(
                        FraudStep(
                            endpoint="/v1/decisions/evaluate",
                            request_name="evaluate[atm]",
                            payload=payload,
                            delay_before_s=delay_s,
                            track_as_fraud=track_flag,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel="atm",
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                        )
                    )

                elif action == "digital_event":
                    ev_type = str(step_spec.get("event_type") or "a2a_transfer")
                    ch = str(step_spec.get("channel") or "mobile_app")
                    beneficiary: tuple[str, str, str] | None = None
                    if ev_type == "a2a_transfer":
                        if step_spec.get("new_beneficiary_per_iteration") or actor_scope == "fan_out_beneficiaries":
                            b_bank, b_acct, b_name = population.pick_beneficiary(
                                rng, force_mismatch=bool(step_spec.get("force_beneficiary_mismatch", False))
                            )
                            b_acct = f"FANOUT-{i:02d}-{uuid4().hex[:8]}"
                            beneficiary = (b_bank, b_acct, b_name)
                        elif step_spec.get("force_beneficiary_mismatch"):
                            beneficiary = population.pick_beneficiary(rng, force_mismatch=True)
                            vars_ctx["beneficiary_bank"], vars_ctx["beneficiary_account"], vars_ctx["beneficiary_name"] = beneficiary
                        else:
                            b_bank = str(_resolve_var(step_spec.get("beneficiary_bank_code"), vars_ctx) or vars_ctx["mule_bank"])
                            b_acct = str(_resolve_var(step_spec.get("beneficiary_account"), vars_ctx) or vars_ctx["mule_account"])
                            b_name = str(_resolve_var(step_spec.get("beneficiary_name"), vars_ctx) or vars_ctx["mule_name"])
                            beneficiary = (b_bank, b_acct, b_name)

                    payload = build_digital_event(
                        tenant_id=tenant_id,
                        customer=cust,
                        event_type=ev_type,
                        channel=ch,
                        rng=rng,
                        session_id=sess_id,
                        device_id=dev_id,
                        ip_address=ip_addr,
                        country_code=country,
                        occurred_at=occ_at,
                        amount=amt,
                        beneficiary=beneficiary,
                        is_fraud=is_fraud_flag,
                        external_scores=scores,
                        extra_metadata=extra_meta,
                    )
                    if step_spec.get("customer_id"):
                        payload["customer_id"] = str(_resolve_var(step_spec["customer_id"], vars_ctx))
                    if step_spec.get("account_id"):
                        payload["account_id"] = str(_resolve_var(step_spec["account_id"], vars_ctx))
                    req_name = "evaluate[a2a]" if ev_type == "a2a_transfer" else "evaluate[login]"
                    steps_out.append(
                        FraudStep(
                            endpoint="/v1/decisions/evaluate",
                            request_name=req_name,
                            payload=payload,
                            delay_before_s=delay_s,
                            track_as_fraud=track_flag,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel=ch,
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                        )
                    )

                elif action == "verify_beneficiary":
                    if step_spec.get("new_beneficiary_per_iteration"):
                        b_bank, b_acct, b_name = population.pick_beneficiary(
                            rng, force_mismatch=bool(step_spec.get("force_beneficiary_mismatch", False))
                        )
                        b_acct = f"ENUM-{i:02d}-{uuid4().hex[:8]}"
                    elif step_spec.get("force_beneficiary_mismatch"):
                        b_bank, b_acct, b_name = population.pick_beneficiary(rng, force_mismatch=True)
                        vars_ctx["beneficiary_bank"], vars_ctx["beneficiary_account"], vars_ctx["beneficiary_name"] = (
                            b_bank,
                            b_acct,
                            b_name,
                        )
                    else:
                        b_bank = str(_resolve_var(step_spec.get("beneficiary_bank_code"), vars_ctx) or vars_ctx["beneficiary_bank"])
                        b_acct = str(_resolve_var(step_spec.get("beneficiary_account"), vars_ctx) or vars_ctx["beneficiary_account"])
                        b_name = str(_resolve_var(step_spec.get("beneficiary_name"), vars_ctx) or vars_ctx["beneficiary_name"])
                    v_amt = amt if amt is not None else (last_amount or 500.0)
                    payload = build_verify_beneficiary_payload(
                        customer=cust,
                        bank_code=b_bank,
                        account=b_acct,
                        expected_name=b_name,
                        amount=v_amt,
                    )
                    steps_out.append(
                        FraudStep(
                            endpoint="/v1/transfers/verify-beneficiary",
                            request_name="verify_beneficiary",
                            payload=payload,
                            delay_before_s=delay_s,
                            track_as_fraud=False,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel=str(step_spec.get("channel") or "mobile_app"),
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                        )
                    )

                elif action == "telemetry_session":
                    payload = build_device_session_payload(
                        customer=cust,
                        rng=rng,
                        session_id=str(sess_id) if sess_id else str(vars_ctx["session_id"]),
                        device_id=str(dev_id) if dev_id else str(vars_ctx["device_id"]),
                        ip_address=ip_addr,
                        is_emulator=bool(step_spec.get("is_emulator", False)),
                        is_rooted=bool(step_spec.get("is_rooted", False)),
                        vpn_detected=step_spec.get("vpn_detected"),
                    )
                    steps_out.append(
                        FraudStep(
                            endpoint="/v1/telemetry/sessions",
                            request_name="telemetry_session",
                            payload=payload,
                            delay_before_s=delay_s,
                            track_as_fraud=False,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel=str(step_spec.get("channel") or "mobile_app"),
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                        )
                    )

                elif action == "onboarding":
                    ch = str(step_spec.get("channel") or "mobile_app")
                    c_id = _resolve_var(step_spec.get("customer_id"), vars_ctx)
                    a_id = _resolve_var(step_spec.get("account_id"), vars_ctx)
                    payload = build_onboarding_event(
                        tenant_id=tenant_id,
                        customer=cust,
                        rng=rng,
                        channel=ch,
                        account_id=str(a_id) if a_id else None,
                        customer_id=str(c_id) if c_id else None,
                        device_id=str(dev_id) if dev_id else None,
                        ip_address=ip_addr,
                        country_code=country,
                        occurred_at=occ_at,
                        is_fraud=is_fraud_flag,
                        external_scores=scores,
                        extra_metadata=extra_meta,
                    )
                    steps_out.append(
                        FraudStep(
                            endpoint="/v1/decisions/evaluate",
                            request_name="evaluate[onboarding]",
                            payload=payload,
                            delay_before_s=delay_s,
                            track_as_fraud=track_flag,
                            pattern=pattern,
                            expected_actions=step_expected,
                            channel="onboarding",
                            is_negative_control=step_is_neg,
                            expected_rule_ids=step_rule_ids,
                        )
                    )

        return steps_out

    def _generate_raw_sequence(
        self,
        *,
        pattern: str,
        cfg: dict[str, Any],
        tenant_id: str,
        population: BankingPopulation,
        rng: random.Random,
    ) -> list[FraudStep]:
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
                    endpoint="/v1/decisions/evaluate",
                    request_name="evaluate[login]",
                    payload=build_digital_event(
                        tenant_id=tenant_id,
                        customer=customer,
                        event_type="sensitive_data_change",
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
                    is_negative_control=True,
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
                        is_negative_control=True,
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
