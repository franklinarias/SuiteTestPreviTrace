"""Onboarding / Branch account opening actor."""

from __future__ import annotations

from locust import task

from stress.actors.base import BaseBankingUser
from stress.datagen.events import build_onboarding_event


class OnboardingUser(BaseBankingUser):
    """Simulates branch and digital onboarding evaluations."""

    weight = 2

    @task
    def evaluate_onboarding(self) -> None:
        if self.maybe_run_fraud_sequence(channels=["onboarding"]):
            return

        tenant = self.ctx.pick_tenant(self.rng)
        customer = self.ctx.population.pick_customer(self.rng)
        payload = build_onboarding_event(
            tenant_id=tenant.tenant_id,
            customer=customer,
            rng=self.rng,
        )
        self.post_decision(
            endpoint="/v1/decisions/evaluate",
            request_name="evaluate[onboarding]",
            tenant=tenant,
            payload=payload,
        )
