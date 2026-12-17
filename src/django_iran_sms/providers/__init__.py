"""SMS provider plugin interfaces and built-in Iranian SMS provider strategies."""

from .base import (
    BaseSmsProvider,
    ProviderField,
    SmsDispatchContext,
    SmsSendResult,
    SmsStatusResult,
)
from .registry import (
    SmsProviderRegistry,
    get_sms_provider,
    get_sms_provider_choices,
    sms_provider_registry,
)

__all__ = [
    "BaseSmsProvider",
    "ProviderField",
    "SmsDispatchContext",
    "SmsProviderRegistry",
    "SmsSendResult",
    "SmsStatusResult",
    "get_sms_provider",
    "get_sms_provider_choices",
    "sms_provider_registry",
]
