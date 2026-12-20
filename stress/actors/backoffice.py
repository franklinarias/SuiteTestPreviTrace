"""Back-office Analyst actor (JWT login, alert inbox, case detail, 3-hop fraud graph expansion)."""

from __future__ import annotations

import types

from locust import between, task

from stress.actors.base import BaseBankingUser
from stress.settings import TenantCredential


class BackofficeAnalystUser(BaseBankingUser):
    """Simulates fraud analysts querying alerts and graphs concurrently with hot-path traffic."""

    weight = 3

    def on_start(self) -> None:
        super().on_start()
        cfg = self.ctx.plan.mix.actors.get("backoffice", {})
        think = cfg.get("think_time_s", [2.0, 6.0])
        self.wait_time = types.MethodType(between(float(think[0]), float(think[1])), self)
        self._tokens: dict[str, str] = {}
        self._alert_ids: dict[str, list[str]] = {}
        for tenant in self.ctx.tenants:
            self._login_tenant(tenant)

    def _login_tenant(self, tenant: TenantCredential) -> str | None:
        if not tenant.analyst_email or not tenant.analyst_password:
            return None
        with self.client.post(
            "/v1/auth/login",
            json={"email": tenant.analyst_email, "password": tenant.analyst_password},
            headers={"Content-Type": "application/json"},
            name="backoffice[login]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                token = str(resp.json().get("access_token", ""))
                if token:
                    self._tokens[tenant.tenant_id] = token
                    resp.success()
                    return token
            resp.failure(f"Analyst login failed ({resp.status_code})")
            return None

    def _jwt_headers(self, tenant: TenantCredential) -> dict[str, str] | None:
        token = self._tokens.get(tenant.tenant_id) or self._login_tenant(tenant)
        if not token:
            return None
        return {
            "Authorization": f"Bearer {token}",
            "X-Tenant-ID": tenant.tenant_id,
        }

    @task(4)
    def browse_alerts(self) -> None:
        tenant = self.ctx.pick_tenant(self.rng)
        headers = self._jwt_headers(tenant)
        if not headers:
            return
        with self.client.get(
            "/v1/cases/alerts?status=open",
            headers=headers,
            name="backoffice[alerts]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 401:
                self._tokens.pop(tenant.tenant_id, None)
                resp.failure("JWT expired")
                return
            if resp.status_code != 200:
                resp.failure(f"HTTP {resp.status_code}")
                return
            data = resp.json()
            items = data if isinstance(data, list) else data.get("alerts", data.get("items", []))
            if isinstance(items, list) and items:
                self._alert_ids[tenant.tenant_id] = [
                    str(a["alert_id"]) for a in items[:20] if isinstance(a, dict) and "alert_id" in a
                ]
            resp.success()

    @task(2)
    def inspect_alert_detail(self) -> None:
        tenant = self.ctx.pick_tenant(self.rng)
        headers = self._jwt_headers(tenant)
        ids = self._alert_ids.get(tenant.tenant_id, [])
        if not headers or not ids:
            return
        alert_id = self.rng.choice(ids)
        with self.client.get(
            f"/v1/cases/alerts/{alert_id}",
            headers=headers,
            name="backoffice[alerts]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}")

    @task(2)
    def expand_fraud_graph(self) -> None:
        tenant = self.ctx.pick_tenant(self.rng)
        headers = self._jwt_headers(tenant)
        if not headers:
            return
        customer = self.ctx.population.pick_customer(self.rng)
        with self.client.get(
            f"/v1/graph/entity/customer/{customer.customer_id}?max_hops=3",
            headers=headers,
            name="backoffice[graph]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}")
