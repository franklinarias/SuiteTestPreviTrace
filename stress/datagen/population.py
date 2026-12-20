"""Deterministic synthetic banking population (customers, accounts, cards, devices, merchants)."""

from __future__ import annotations

import random
from dataclasses import dataclass

from stress.datagen.cards import SyntheticCard, make_synthetic_card
from stress.datagen.distributions import NORMAL_MCCS, MCCProfile, sample_pareto_index

SEGMENTS: tuple[str, ...] = ("retail", "retail", "retail", "pyme", "premium")

# Known beneficiaries matching PreviTrace's LocalBeneficiaryDirectory + extra synthetic ones
KNOWN_BENEFICIARIES: tuple[tuple[str, str, str], ...] = (
    ("BANCO_GENERAL", "04-01-99-123456-7", "Maria Elena Gomez"),
    ("BANISTMO", "01-55-88-765432-1", "Distribuidora Istmo SA"),
    ("BAC_CREDOMATIC", "10-20-30-405060-9", "Juan Carlos Mendoza"),
)

EXTRA_BANKS: tuple[str, ...] = ("BANCO_GENERAL", "BANISTMO", "BAC_CREDOMATIC", "GLOBAL_BANK", "BANESCO")


@dataclass(frozen=True)
class SyntheticMerchant:
    merchant_id: str
    mcc: str
    country_code: str


@dataclass(frozen=True)
class SyntheticCustomer:
    customer_id: str
    account_id: str
    segment: str
    country_code: str
    card: SyntheticCard
    device_id: str
    ip_address: str
    favorite_merchant: SyntheticMerchant


class BankingPopulation:
    """In-memory deterministic pool of customers & merchants for realistic stateful traffic."""

    def __init__(self, *, size: int = 50_000, seed: int = 42, merchant_count: int = 500) -> None:
        self.size = max(10, size)
        self.seed = seed
        self._rng = random.Random(seed)
        self.merchants: list[SyntheticMerchant] = self._build_merchants(merchant_count)
        # Pre-generate active hot-set (top 5,000) and generate tail lazily for fast startup
        self._eager_count = min(self.size, 5_000)
        self._customers: dict[int, SyntheticCustomer] = {}
        for idx in range(self._eager_count):
            self._customers[idx] = self._create_customer(idx)

    def _build_merchants(self, count: int) -> list[SyntheticMerchant]:
        merchants: list[SyntheticMerchant] = []
        for idx in range(count):
            profile: MCCProfile = NORMAL_MCCS[idx % len(NORMAL_MCCS)]
            merchants.append(
                SyntheticMerchant(
                    merchant_id=f"MERCH-{profile.mcc}-{idx:05d}",
                    mcc=profile.mcc,
                    country_code="PA" if idx % 10 != 0 else "US",
                )
            )
        return merchants

    def _create_customer(self, idx: int) -> SyntheticCustomer:
        rng = random.Random(self.seed * 1_000_003 + idx)
        segment = rng.choice(SEGMENTS)
        country = "PA" if rng.random() < 0.90 else rng.choice(("CO", "CR", "US", "MX"))
        card = make_synthetic_card(rng)
        # RFC 5737 / private-style synthetic client IPs
        octet2 = 16 + (idx // 65025) % 15
        octet3 = (idx // 255) % 255
        octet4 = (idx % 254) + 1
        ip = f"172.{octet2}.{octet3}.{octet4}"
        fav = self.merchants[idx % len(self.merchants)]
        return SyntheticCustomer(
            customer_id=f"CUST-ST-{idx:06d}",
            account_id=f"ACCT-ST-{idx:06d}",
            segment=segment,
            country_code=country,
            card=card,
            device_id=f"dev-st-{idx:06d}",
            ip_address=ip,
            favorite_merchant=fav,
        )

    def get_customer(self, idx: int) -> SyntheticCustomer:
        idx = idx % self.size
        cust = self._customers.get(idx)
        if cust is None:
            cust = self._create_customer(idx)
            if len(self._customers) < 25_000:
                self._customers[idx] = cust
        return cust

    def pick_customer(self, rng: random.Random) -> SyntheticCustomer:
        idx = sample_pareto_index(rng, self.size)
        return self.get_customer(idx)

    def pick_merchant(self, rng: random.Random, customer: SyntheticCustomer) -> SyntheticMerchant:
        if rng.random() < 0.35:
            return customer.favorite_merchant
        return rng.choice(self.merchants)

    def pick_beneficiary(self, rng: random.Random, *, force_mismatch: bool = False) -> tuple[str, str, str]:
        """Return (bank_code, account, expected_name)."""
        if force_mismatch:
            bank, acct, _ = rng.choice(KNOWN_BENEFICIARIES)
            return bank, acct, "Nombre Incorrecto Sospechoso"
        if rng.random() < 0.60:
            return rng.choice(KNOWN_BENEFICIARIES)
        bank = rng.choice(EXTRA_BANKS)
        acct = f"04-{rng.randint(10, 99)}-{rng.randint(10, 99)}-{rng.randint(100000, 999999)}-{rng.randint(0, 9)}"
        name = f"Beneficiario Sintetico {rng.randint(100, 9999)}"
        return bank, acct, name
