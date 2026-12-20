"""Main Locustfile dynamically configuring banking actor weights and LoadTestShape from STRESS_PLAN_PATH."""

from __future__ import annotations

from stress.actors.atm_network import ATMNetworkUser
from stress.actors.backoffice import BackofficeAnalystUser
from stress.actors.base import SharedStressContext
from stress.actors.card_authorizer import CardAuthorizerUser
from stress.actors.core_cdc import CoreCDCUser
from stress.actors.digital_banking import DigitalBankingUser
from stress.actors.onboarding import OnboardingUser
from stress.shapes.profiles import DynamicPreviTraceShape

_ACTOR_MAP = {
    "card_authorizer": CardAuthorizerUser,
    "atm_network": ATMNetworkUser,
    "digital_banking": DigitalBankingUser,
    "core_cdc": CoreCDCUser,
    "onboarding": OnboardingUser,
    "backoffice": BackofficeAnalystUser,
}


def _apply_mix_weights() -> None:
    ctx = SharedStressContext.get()
    actors_cfg = dict(ctx.plan.mix.actors)
    for k, v in ctx.plan.scenario.override_actors.items():
        merged = dict(actors_cfg.get(k, {}))
        merged.update(v)
        actors_cfg[k] = merged

    for name, cls in _ACTOR_MAP.items():
        w = int(actors_cfg.get(name, {}).get("weight", 0))
        cls.weight = max(0, w)
        if w <= 0:
            cls.abstract = True
        else:
            cls.abstract = False


_apply_mix_weights()

__all__ = [
    "ATMNetworkUser",
    "BackofficeAnalystUser",
    "CardAuthorizerUser",
    "CoreCDCUser",
    "DigitalBankingUser",
    "DynamicPreviTraceShape",
    "OnboardingUser",
]
