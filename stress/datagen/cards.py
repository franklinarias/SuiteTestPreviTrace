"""PCI-safe synthetic test card generator (test BINs only, Luhn-valid, never real PANs)."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass

# Exclusively well-known synthetic test BINs (Visa/Mastercard sandbox ranges)
TEST_BINS: tuple[str, ...] = (
    "411111",
    "400000",
    "424242",
    "520000",
    "555555",
    "510510",
)


@dataclass(frozen=True)
class SyntheticCard:
    pan: str  # Only sent to /v1/edge/tokenize-and-evaluate
    pan_token: str
    pan_bin: str
    pan_last4: str


def luhn_checksum(digits: str) -> int:
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10


def is_valid_luhn(pan: str) -> bool:
    if not pan.isdigit() or not (13 <= len(pan) <= 19):
        return False
    return luhn_checksum(pan) == 0


def generate_test_pan(rng: random.Random, *, bin_prefix: str | None = None) -> str:
    """Generate a 16-digit Luhn-valid synthetic test PAN from a test BIN."""
    prefix = bin_prefix or rng.choice(TEST_BINS)
    if prefix not in TEST_BINS:
        raise ValueError(f"Refusing non-test BIN '{prefix}'. Must be one of {TEST_BINS}.")
    body = prefix + "".join(str(rng.randint(0, 9)) for _ in range(9))
    check = (10 - luhn_checksum(body + "0")) % 10
    return body + str(check)


def make_synthetic_card(rng: random.Random, *, bin_prefix: str | None = None) -> SyntheticCard:
    pan = generate_test_pan(rng, bin_prefix=bin_prefix)
    digest = hashlib.sha256(f"previtrace-stress-tok:{pan}".encode()).hexdigest()[:24]
    return SyntheticCard(
        pan=pan,
        pan_token=f"tok_stress_{digest}",
        pan_bin=pan[:6],
        pan_last4=pan[-4:],
    )
