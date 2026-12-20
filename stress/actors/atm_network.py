"""ATM Network actor (cash withdrawals, PIN failures, temporal correlation triggers)."""

from __future__ import annotations

from locust import task

from stress.actors.base import BaseBankingUser
from stress.datagen.events import build_atm_event


class ATMNetworkUser(BaseBankingUser):
    """Simulates an ATM switch generating withdrawals and PIN failure events."""

    weight = 10

    def on_start(self) -> None:
        super().on_start()
        cfg = self.ctx.plan.mix.actors.get("atm_network", {})
        self.pin_fail_ratio = float(cfg.get("pin_fail_ratio", 0.08))

    @task
    def atm_operation(self) -> None:
        if self.maybe_run_fraud_sequence(preferred_patterns=["atm_pin_bruteforce"]):
            return

        tenant = self.ctx.pick_tenant(self.rng)
        customer = self.ctx.population.pick_customer(self.rng)
        event_type = "atm_pin_fail" if self.rng.random() < self.pin_fail_ratio else "card_auth"
        payload = build_atm_event(
            tenant_id=tenant.tenant_id,
            customer=customer,
            rng=self.rng,
            event_type=event_type,
        )
        self.post_decision(
            endpoint="/v1/decisions/evaluate",
            request_name="evaluate[atm]",
            tenant=tenant,
            payload=payload,
        )
