"""Banking actor classes for Locust."""

from stress.actors.atm_network import ATMNetworkUser
from stress.actors.backoffice import BackofficeAnalystUser
from stress.actors.card_authorizer import CardAuthorizerUser
from stress.actors.core_cdc import CoreCDCUser
from stress.actors.digital_banking import DigitalBankingUser
from stress.actors.onboarding import OnboardingUser

__all__ = [
    "ATMNetworkUser",
    "BackofficeAnalystUser",
    "CardAuthorizerUser",
    "CoreCDCUser",
    "DigitalBankingUser",
    "OnboardingUser",
]
