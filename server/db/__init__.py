"""Database package exports."""

from .config import HospitalConfig, hash_phone, mask_phone
from .repository import (
    ALLOWED_BOOKABLE_WARDS,
    RESTRICTED_WARDS,
    AccessDeniedError,
    AuthRequiredError,
    HospitalRepository,
    PolicyViolationError,
    ProviderOutageError,
    ResourceUnavailableError,
)

__all__ = [
    "ALLOWED_BOOKABLE_WARDS",
    "RESTRICTED_WARDS",
    "AccessDeniedError",
    "AuthRequiredError",
    "HospitalConfig",
    "HospitalRepository",
    "PolicyViolationError",
    "ProviderOutageError",
    "ResourceUnavailableError",
    "hash_phone",
    "mask_phone",
]
