"""Factories generating CanonicalEvent, Edge PAN, DeviceSession, and Beneficiary payloads."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from stress.datagen.distributions import (
    MCC_CATALOG,
    sample_external_scores,
    sample_lognormal_amount,
)
from stress.datagen.population import BankingPopulation, SyntheticCustomer

_MCC_MAP = {m.mcc: m for m in MCC_CATALOG}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def build_card_auth_event(
    *,
    tenant_id: str,
    customer: SyntheticCustomer,
    population: BankingPopulation,
    channel: str,
    rng: random.Random,
    edge_raw_pan: bool = False,
    amount: float | None = None,
    mcc: str | None = None,
    merchant_id: str | None = None,
    device_id: str | None = None,
    session_id: str | None = None,
    ip_address: str | None = None,
    country_code: str | None = None,
    occurred_at: str | None = None,
    is_fraud: bool = False,
    extra_metadata: dict[str, Any] | None = None,
    external_scores: dict[str, Any] | None = None,
    pan_token: str | None = None,
    pan_bin: str | None = None,
    pan_last4: str | None = None,
) -> dict[str, Any]:
    merchant = population.pick_merchant(rng, customer)
    chosen_mcc = mcc or merchant.mcc
    mcc_prof = _MCC_MAP.get(chosen_mcc)
    if amount is None:
        median = mcc_prof.median_usd if mcc_prof else 55.0
        sigma = mcc_prof.sigma if mcc_prof else 0.75
        amount = sample_lognormal_amount(rng, median=median, sigma=sigma)

    resolved_scores = (
        external_scores
        if external_scores is not None
        else sample_external_scores(rng, is_fraud=is_fraud)
    )
    payload: dict[str, Any] = {
        "event_id": str(uuid4()),
        "tenant_id": tenant_id,
        "occurred_at": occurred_at or _now_iso(),
        "event_type": "card_auth",
        "channel": channel,
        "account_id": customer.account_id,
        "customer_id": customer.customer_id,
        "amount": f"{amount:.2f}",
        "currency": "USD",
        "mcc": chosen_mcc,
        "merchant_id": merchant_id or merchant.merchant_id,
        "device_id": device_id if device_id is not None else (customer.device_id if channel == "ecom" else None),
        "ip_address": ip_address or (customer.ip_address if channel == "ecom" else None),
        "country_code": country_code or (customer.country_code if channel == "pos" else merchant.country_code),
        "external_scores": resolved_scores,
        "metadata": {"segment": customer.segment, "stress_suite": True, **(extra_metadata or {})},
    }
    if session_id is not None:
        payload["session_id"] = session_id
    if edge_raw_pan:
        payload["pan"] = customer.card.pan
    else:
        payload["pan_token"] = pan_token or customer.card.pan_token
        payload["pan_bin"] = pan_bin or customer.card.pan_bin
        payload["pan_last4"] = pan_last4 or customer.card.pan_last4
    return payload


def build_atm_event(
    *,
    tenant_id: str,
    customer: SyntheticCustomer,
    rng: random.Random,
    event_type: str = "card_auth",
    amount: float | None = None,
    occurred_at: str | None = None,
    country_code: str | None = None,
    merchant_id: str | None = None,
    is_fraud: bool = False,
    external_scores: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    is_withdrawal = event_type == "card_auth"
    amt = (
        amount
        if amount is not None
        else (round(rng.choice([20, 40, 60, 100, 150, 200, 300, 500]), 2) if is_withdrawal else 0.0)
    )
    resolved_scores = (
        external_scores
        if external_scores is not None
        else sample_external_scores(rng, is_fraud=is_fraud)
    )
    return {
        "event_id": str(uuid4()),
        "tenant_id": tenant_id,
        "occurred_at": occurred_at or _now_iso(),
        "event_type": event_type,
        "channel": "atm",
        "account_id": customer.account_id,
        "customer_id": customer.customer_id,
        "pan_token": customer.card.pan_token,
        "pan_bin": customer.card.pan_bin,
        "pan_last4": customer.card.pan_last4,
        "amount": f"{amt:.2f}" if is_withdrawal else None,
        "currency": "USD",
        "mcc": "6011",
        "merchant_id": merchant_id or f"ATM-PA-{rng.randint(1, 250):03d}",
        "country_code": country_code or customer.country_code,
        "external_scores": resolved_scores,
        "metadata": {"segment": customer.segment, "stress_suite": True, **(extra_metadata or {})},
    }


def build_device_session_payload(
    *,
    customer: SyntheticCustomer,
    rng: random.Random,
    session_id: str | None = None,
    device_id: str | None = None,
    ip_address: str | None = None,
    is_emulator: bool = False,
    is_rooted: bool = False,
    vpn_detected: bool | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id or f"sess-{uuid4().hex[:16]}",
        "device_id": device_id or customer.device_id,
        "ip_address": ip_address or customer.ip_address,
        "user_agent": "PreviTraceStressMobile/2.4 (Android 15)" if rng.random() < 0.7 else "Mozilla/5.0",
        "client_signals": {
            "is_emulator": is_emulator,
            "is_rooted": is_rooted,
            "vpn_detected": is_emulator if vpn_detected is None else vpn_detected,
            "timezone_offset": -300,
        },
        "metadata": {"stress_suite": True},
    }


def build_verify_beneficiary_payload(
    *,
    customer: SyntheticCustomer,
    bank_code: str,
    account: str,
    expected_name: str,
    amount: float,
) -> dict[str, Any]:
    return {
        "customer_id": customer.customer_id,
        "destination_bank_code": bank_code,
        "beneficiary_account_or_alias": account,
        "expected_beneficiary_name": expected_name,
        "amount": round(max(amount, 1.0), 2),
    }


def build_digital_event(
    *,
    tenant_id: str,
    customer: SyntheticCustomer,
    event_type: str,
    channel: str,
    rng: random.Random,
    session_id: str | None = None,
    device_id: str | None = None,
    ip_address: str | None = None,
    country_code: str | None = None,
    occurred_at: str | None = None,
    amount: float | None = None,
    beneficiary: tuple[str, str, str] | None = None,
    is_fraud: bool = False,
    external_scores: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved_scores = (
        external_scores
        if external_scores is not None
        else sample_external_scores(rng, is_fraud=is_fraud)
    )
    payload: dict[str, Any] = {
        "event_id": str(uuid4()),
        "tenant_id": tenant_id,
        "occurred_at": occurred_at or _now_iso(),
        "event_type": event_type,
        "channel": channel,
        "account_id": customer.account_id,
        "customer_id": customer.customer_id,
        "device_id": device_id or customer.device_id,
        "session_id": session_id,
        "ip_address": ip_address or customer.ip_address,
        "country_code": country_code or customer.country_code,
        "external_scores": resolved_scores,
        "metadata": {"segment": customer.segment, "stress_suite": True, **(extra_metadata or {})},
    }
    if event_type == "a2a_transfer":
        amt = amount if amount is not None else sample_lognormal_amount(rng, median=180.0, sigma=1.1, max_amount=15000.0)
        payload["amount"] = f"{amt:.2f}"
        payload["currency"] = "USD"
        if beneficiary:
            bank_code, acct, name = beneficiary
            payload["beneficiary_bank_code"] = bank_code
            payload["beneficiary_account"] = acct
            payload["beneficiary_name"] = name
    return payload


def build_onboarding_event(
    *,
    tenant_id: str,
    customer: SyntheticCustomer,
    rng: random.Random,
    channel: str | None = None,
    account_id: str | None = None,
    customer_id: str | None = None,
    device_id: str | None = None,
    ip_address: str | None = None,
    country_code: str | None = None,
    occurred_at: str | None = None,
    is_fraud: bool = False,
    external_scores: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved_scores = (
        external_scores
        if external_scores is not None
        else sample_external_scores(rng, is_fraud=is_fraud)
    )
    return {
        "event_id": str(uuid4()),
        "tenant_id": tenant_id,
        "occurred_at": occurred_at or _now_iso(),
        "event_type": "onboarding",
        "channel": channel or ("branch" if rng.random() < 0.4 else "mobile_app"),
        "account_id": account_id or f"ACCT-NEW-{uuid4().hex[:8]}",
        "customer_id": customer_id or f"CUST-NEW-{uuid4().hex[:8]}",
        "device_id": device_id or customer.device_id,
        "ip_address": ip_address or customer.ip_address,
        "country_code": country_code or customer.country_code,
        "external_scores": resolved_scores,
        "metadata": {"segment": "retail", "stress_suite": True, "kyc_tier": "standard", **(extra_metadata or {})},
    }
