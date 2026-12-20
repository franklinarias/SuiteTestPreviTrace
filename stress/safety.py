"""Safety guards preventing accidental execution against real production or real PANs."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx

ALLOWED_LOCAL_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "::1"}
FORBIDDEN_SAD_FIELDS = frozenset({"cvv", "cvc", "cvv2", "cvc2", "pin", "pin_block", "track1", "track2"})


class SafetyViolationError(RuntimeError):
    """Raised when a stress test violates environment or PCI safety guardrails."""


def assert_target_is_safe(
    target_url: str,
    *,
    allow_prod: bool = False,
    confirm_tenant: str | None = None,
    tenant_ids: list[str] | None = None,
) -> None:
    """Verify the target URL is local or explicitly confirmed for non-local execution."""
    parsed = urlparse(target_url)
    host = (parsed.hostname or "").lower()

    if host not in ALLOWED_LOCAL_HOSTS and not allow_prod:
        raise SafetyViolationError(
            f"Refusing to run stress suite against non-local host '{host}'. "
            "Pass --allow-prod and --confirm-tenant <uuid> explicitly if this is a dedicated QA/pilot host."
        )

    if allow_prod and tenant_ids:
        if not confirm_tenant or confirm_tenant.lower() not in {t.lower() for t in tenant_ids}:
            raise SafetyViolationError(
                "With --allow-prod you must pass --confirm-tenant <uuid> matching one of the target stress tenants."
            )

    if os.getenv("ENV", "").strip().lower() == "production" and not allow_prod:
        raise SafetyViolationError(
            "ENV=production detected in shell environment. Refusing to run without --allow-prod."
        )


def check_target_health(target_url: str, timeout_s: float = 5.0) -> dict[str, object]:
    """Verify PreviTrace /health responds 200 OK."""
    url = f"{target_url.rstrip('/')}/health"
    try:
        resp = httpx.get(url, timeout=timeout_s)
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {"status": "ok"}
    except Exception as exc:
        raise SafetyViolationError(f"PreviTrace health check failed at {url}: {exc}") from exc


def assert_payload_is_pci_safe(payload: dict[str, object], *, allow_pan: bool = False) -> None:
    """Ensure synthetic payloads never include SAD fields (CVV/CVC/PIN/Track)."""
    lowered = {k.lower() for k in payload}
    found_sad = lowered & FORBIDDEN_SAD_FIELDS
    if found_sad:
        raise SafetyViolationError(f"PCI violation: SAD fields forbidden in payload: {sorted(found_sad)}")
    if not allow_pan and "pan" in lowered:
        raise SafetyViolationError("PCI violation: raw 'pan' only permitted on /v1/edge/tokenize-and-evaluate.")
