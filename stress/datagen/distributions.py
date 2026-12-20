"""Realistic statistical distributions for banking transactions (Pareto, lognormal, MCCs)."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class MCCProfile:
    mcc: str
    label: str
    median_usd: float
    sigma: float
    high_risk: bool = False


MCC_CATALOG: tuple[MCCProfile, ...] = (
    MCCProfile("5411", "Supermercados", 48.0, 0.70),
    MCCProfile("5541", "Estaciones de gasolina", 38.0, 0.45),
    MCCProfile("5812", "Restaurantes", 32.0, 0.65),
    MCCProfile("5814", "Comida rápida", 14.0, 0.50),
    MCCProfile("5912", "Farmacias", 26.0, 0.60),
    MCCProfile("5311", "Tiendas por departamento", 85.0, 0.80),
    MCCProfile("5999", "E-Commerce general", 72.0, 0.90),
    MCCProfile("4814", "Telecomunicaciones", 45.0, 0.45),
    MCCProfile("4121", "Transporte / Rideshare", 12.0, 0.55),
    MCCProfile("5732", "Electrónica", 220.0, 0.85),
    MCCProfile("7011", "Hoteles / Viajes", 190.0, 0.75),
    MCCProfile("7995", "Apuestas / Gaming", 150.0, 0.95, high_risk=True),
    MCCProfile("6051", "Cripto / Quasi-Cash", 320.0, 1.00, high_risk=True),
)

NORMAL_MCCS: tuple[MCCProfile, ...] = tuple(m for m in MCC_CATALOG if not m.high_risk)
HIGH_RISK_MCCS: tuple[MCCProfile, ...] = tuple(m for m in MCC_CATALOG if m.high_risk)


def sample_pareto_index(rng: random.Random, population_size: int, alpha: float = 1.16) -> int:
    """Select customer index with ~80/20 Pareto skew (alpha ≈ 1.16 -> top 20% get ~80% traffic)."""
    if population_size <= 1:
        return 0
    u = max(rng.random(), 1e-9)
    # Power-law index in [0, population_size - 1]
    idx = int(population_size * (u ** (alpha * 2.2)))
    return min(max(idx, 0), population_size - 1)


def sample_lognormal_amount(
    rng: random.Random,
    *,
    median: float,
    sigma: float,
    min_amount: float = 1.0,
    max_amount: float = 25000.0,
) -> float:
    """Draw a positive USD amount from a log-normal distribution, rounded to 2 decimals."""
    mu = math.log(max(median, 0.5))
    val = rng.lognormvariate(mu, sigma)
    clamped = min(max(val, min_amount), max_amount)
    return round(clamped, 2)


def sample_external_scores(rng: random.Random, *, is_fraud: bool = False) -> dict[str, float | int]:
    """Generate realistic Visa VAA (01-99), Mastercard DI (0-999), and device_risk (0-1)."""
    if is_fraud:
        vaa = rng.randint(78, 98)
        mc_di = rng.randint(720, 990)
        dev_risk = round(rng.uniform(0.75, 0.99), 2)
    else:
        vaa = max(1, min(99, int(rng.expovariate(1 / 14.0)) + 1))
        mc_di = max(10, min(999, int(rng.expovariate(1 / 110.0)) + 10))
        dev_risk = round(min(0.45, rng.betavariate(1.2, 8.0)), 2)
    return {"vaa": vaa, "mc_di": mc_di, "device_risk": dev_risk}
