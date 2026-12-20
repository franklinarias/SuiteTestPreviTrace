"""Legacy Core Banking CDC actor (Debezium -> /v1/decisions/ingest-async with intentional duplicates)."""

from __future__ import annotations

from collections import deque

from locust import task

from stress.actors.base import BaseBankingUser
from stress.datagen.events import build_card_auth_event


class CoreCDCUser(BaseBankingUser):
    """Simulates a legacy core Debezium CDC bridge pushing post-transaction events with retries."""

    weight = 10

    def on_start(self) -> None:
        super().on_start()
        cfg = self.ctx.plan.mix.actors.get("core_cdc", {})
        self.duplicate_ratio = float(cfg.get("duplicate_ratio", 0.05))
        self._recent: deque[tuple[str, str, dict]] = deque(maxlen=200)

    @task
    def ingest_cdc_event(self) -> None:
        if self.maybe_run_fraud_sequence(channels=["cdc"]):
            return

        # Intentional duplicate delivery to stress idempotency under load
        if self._recent and self.rng.random() < self.duplicate_ratio:
            tenant_id, idem_key, payload = self.rng.choice(self._recent)
            tenant = next((t for t in self.ctx.tenants if t.tenant_id == tenant_id), self.ctx.tenants[0])
            body = self.post_decision(
                endpoint="/v1/decisions/ingest-async",
                request_name="ingest_async[cdc]",
                tenant=tenant,
                payload=payload,
                idempotency_key=idem_key,
            )
            if body is not None:
                is_dup = body.get("status") == "duplicate_ignored"
                self.ctx.record_idempotency_check(
                    tenant_id=tenant.tenant_id,
                    key=idem_key,
                    replayed=is_dup,
                    same_decision=is_dup,
                )
            return

        tenant = self.ctx.pick_tenant(self.rng)
        customer = self.ctx.population.pick_customer(self.rng)
        payload = build_card_auth_event(
            tenant_id=tenant.tenant_id,
            customer=customer,
            population=self.ctx.population,
            channel="pos" if self.rng.random() < 0.7 else "ecom",
            rng=self.rng,
            extra_metadata={"source": "debezium_cdc_sim"},
        )
        idem_key = f"cdc-{payload['event_id']}"
        body = self.post_decision(
            endpoint="/v1/decisions/ingest-async",
            request_name="ingest_async[cdc]",
            tenant=tenant,
            payload=payload,
            idempotency_key=idem_key,
        )
        if body is not None:
            self._recent.append((tenant.tenant_id, idem_key, payload))
