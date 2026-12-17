"""Exceptions raised by django-iran-sms."""

from __future__ import annotations


class IranSmsError(Exception):
    """Base exception for all django-iran-sms failures."""


class SmsConfigurationError(IranSmsError):
    """Raised when an SMS provider configuration or encryption key is invalid."""


class SmsProviderAPIError(IranSmsError):
    """Raised when an external SMS provider API call fails or returns an error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str = "",
        response_data: dict | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_code = provider_code
        self.response_data = response_data or {}
        self.retryable = retryable


class SmsRetryableError(SmsProviderAPIError):
    """Raised for transient SMS provider/network failures eligible for retry."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str = "",
        response_data: dict | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            provider_code=provider_code,
            response_data=response_data,
            retryable=True,
        )


class SmsStateError(IranSmsError):
    """Raised when an SMS message cannot transition from its current state."""


class SmsValidationError(IranSmsError):
    """Raised when SMS input fields (recipient, message, pattern tokens) are invalid."""
