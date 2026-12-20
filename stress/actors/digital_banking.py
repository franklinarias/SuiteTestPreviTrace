"""Digital Banking actor (mobile_app & web: device session, login, SBP beneficiary check, A2A transfer)."""

from __future__ import annotations

from locust import task

from stress.actors.base import BaseBankingUser
from stress.datagen.distributions import sample_lognormal_amount
from stress.datagen.events import (
    build_device_session_payload,
    build_digital_event,
    build_verify_beneficiary_payload,
)


class DigitalBankingUser(BaseBankingUser):
    """Simulates mobile/web banking flows: telemetry sessions, logins, device changes, and A2A transfers."""

    weight = 20

    def on_start(self) -> None:
        super().on_start()
        cfg = self.ctx.plan.mix.actors.get("digital_banking", {})
        flow = cfg.get("flow", {"login": 0.45, "transfer": 0.35, "device_change": 0.10, "sensitive_change": 0.10})
        self.flow_keys = list(flow.keys())
        self.flow_weights = [float(v) for v in flow.values()]
        self.verify_ratio = float(cfg.get("verify_beneficiary_ratio", 0.85))

    @task
    def digital_banking_flow(self) -> None:
        if self.maybe_run_fraud_sequence(
            preferred_patterns=["a2a_high_value_mule", "ato_transfer", "mule_ring"]
        ):
            return

        tenant = self.ctx.pick_tenant(self.rng)
        customer = self.ctx.population.pick_customer(self.rng)
        channel = "mobile_app" if self.rng.random() < 0.72 else "web"
        action = self.rng.choices(self.flow_keys, weights=self.flow_weights, k=1)[0]

        # 1. Register device telemetry session for logins and transfers
        session_id: str | None = None
        if action in ("login", "transfer"):
            sess_payload = build_device_session_payload(customer=customer, rng=self.rng)
            session_id = str(sess_payload["session_id"])
            self.post_decision(
                endpoint="/v1/telemetry/sessions",
                request_name="telemetry_session",
                tenant=tenant,
                payload=sess_payload,
            )

        if action == "login":
            ev = build_digital_event(
                tenant_id=tenant.tenant_id,
                customer=customer,
                event_type="login",
                channel=channel,
                rng=self.rng,
                session_id=session_id,
            )
            self.post_decision(
                endpoint="/v1/decisions/evaluate",
                request_name="evaluate[login]",
                tenant=tenant,
                payload=ev,
            )
        elif action == "transfer":
            amt = sample_lognormal_amount(self.rng, median=180.0, sigma=1.0, max_amount=8000.0)
            bank, acct, name = self.ctx.population.pick_beneficiary(self.rng)
            if self.rng.random() < self.verify_ratio:
                verify_payload = build_verify_beneficiary_payload(
                    customer=customer,
                    bank_code=bank,
                    account=acct,
                    expected_name=name,
                    amount=amt,
                )
                self.post_decision(
                    endpoint="/v1/transfers/verify-beneficiary",
                    request_name="verify_beneficiary",
                    tenant=tenant,
                    payload=verify_payload,
                )
            ev = build_digital_event(
                tenant_id=tenant.tenant_id,
                customer=customer,
                event_type="a2a_transfer",
                channel=channel,
                rng=self.rng,
                session_id=session_id,
                amount=amt,
                beneficiary=(bank, acct, name),
            )
            self.post_decision(
                endpoint="/v1/decisions/evaluate",
                request_name="evaluate[a2a]",
                tenant=tenant,
                payload=ev,
            )
        elif action == "device_change":
            ev = build_digital_event(
                tenant_id=tenant.tenant_id,
                customer=customer,
                event_type="device_change",
                channel=channel,
                rng=self.rng,
            )
            self.post_decision(
                endpoint="/v1/decisions/evaluate",
                request_name="evaluate[login]",
                tenant=tenant,
                payload=ev,
            )
        else:
            ev = build_digital_event(
                tenant_id=tenant.tenant_id,
                customer=customer,
                event_type="sensitive_data_change",
                channel=channel,
                rng=self.rng,
            )
            self.post_decision(
                endpoint="/v1/decisions/evaluate",
                request_name="evaluate[login]",
                tenant=tenant,
                payload=ev,
            )
