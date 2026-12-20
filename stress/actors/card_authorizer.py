"""Card Authorizer / Payment Switch actor (POS & E-Commerce, edge PAN tokenization, idempotency replay)."""

from __future__ import annotations

from locust import task

from stress.actors.base import BaseBankingUser
from stress.datagen.events import build_card_auth_event


class CardAuthorizerUser(BaseBankingUser):
    """Simulates a Visa/Mastercard card switch sending real-time POS and ECOM authorizations."""

    weight = 55

    def on_start(self) -> None:
        super().on_start()
        cfg = self.ctx.plan.mix.actors.get("card_authorizer", {})
        channels = cfg.get("channels", {"pos": 0.65, "ecom": 0.35})
        self.pos_prob = float(channels.get("pos", 0.65))
        self.edge_ratio = float(cfg.get("edge_tokenize_ratio", 0.20))
        self.replay_ratio = float(cfg.get("idempotency_replay_ratio", 0.03))

    @task
    def authorize_card(self) -> None:
        if self.maybe_run_fraud_sequence(
            preferred_patterns=[
                "ecom_high_value",
                "cross_border_zscore",
                "native_signals_attack",
                "card_testing",
                "velocity_burst",
                "high_risk_mcc_and_ip",
            ]
        ):
            return

        tenant = self.ctx.pick_tenant(self.rng)
        customer = self.ctx.population.pick_customer(self.rng)
        channel = "pos" if self.rng.random() < self.pos_prob else "ecom"
        use_edge = self.rng.random() < self.edge_ratio

        payload = build_card_auth_event(
            tenant_id=tenant.tenant_id,
            customer=customer,
            population=self.ctx.population,
            channel=channel,
            rng=self.rng,
            edge_raw_pan=use_edge,
        )
        endpoint = "/v1/edge/tokenize-and-evaluate" if use_edge else "/v1/decisions/evaluate"
        req_name = f"evaluate[{channel}_edge]" if use_edge else f"evaluate[{channel}]"
        idem_key = f"card-{payload['event_id']}"

        first = self.post_decision(
            endpoint=endpoint,
            request_name=req_name,
            tenant=tenant,
            payload=payload,
            idempotency_key=idem_key,
        )

        # Periodically simulate switch timeout retry with the exact same X-Idempotency-Key
        if first and self.rng.random() < self.replay_ratio:
            with self.client.post(
                endpoint,
                json=payload,
                headers=self._m2m_headers(tenant, idempotency_key=idem_key),
                name=req_name,
                catch_response=True,
            ) as resp:
                if resp.status_code == 200:
                    replayed = resp.headers.get("X-Idempotent-Replay", "").lower() == "true"
                    same_id = resp.json().get("decision_id") == first.get("decision_id")
                    self.ctx.record_idempotency_check(
                        tenant_id=tenant.tenant_id,
                        key=idem_key,
                        replayed=replayed,
                        same_decision=same_id,
                    )
                    if replayed and same_id:
                        resp.success()
                    else:
                        resp.failure(f"Idempotency mismatch: replayed={replayed}, same_id={same_id}")
                else:
                    resp.failure(f"Replay HTTP {resp.status_code}")
