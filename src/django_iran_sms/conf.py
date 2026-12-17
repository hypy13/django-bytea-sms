"""Dynamic settings wrapper for django-iran-sms."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.test.signals import setting_changed
from django.utils.module_loading import import_string

DEFAULTS: dict[str, Any] = {
    "ENCRYPTION_KEY": None,
    "EXTRA_PROVIDERS": (),
    "HTTP_TIMEOUT_SECONDS": 15,
    "ASYNC_DISPATCHER": None,
    "DEFAULT_COUNTRY_CODE": "IR",
    "MASK_SENSITIVE_BODY_IN_LOGS": True,
    "ALLOW_INSECURE_HTTP_URLS": False,
}


class AppSettings:
    """Read configuration from ``settings.IRAN_SMS`` with typed defaults."""

    def __init__(self, namespace: str = "IRAN_SMS", defaults: dict[str, Any] | None = None) -> None:
        self.namespace = namespace
        self.defaults = defaults or DEFAULTS

    @property
    def user_settings(self) -> dict[str, Any]:
        return getattr(settings, self.namespace, {}) or {}

    def __getattr__(self, attr: str) -> Any:
        if attr not in self.defaults:
            raise AttributeError(f"Invalid IRAN_SMS setting: {attr!r}")
        user = self.user_settings
        value = user[attr] if attr in user else self.defaults[attr]
        if attr == "ASYNC_DISPATCHER" and isinstance(value, str) and value:
            return import_string(value)
        return value


app_settings = AppSettings()


def _reload_settings(**kwargs: Any) -> None:
    if kwargs.get("setting") in {"IRAN_SMS", "SECRET_KEY"}:
        from .crypto import clear_cipher_cache
        from .providers.registry import sms_provider_registry

        clear_cipher_cache()
        if kwargs.get("setting") == "IRAN_SMS":
            sms_provider_registry.reload()


setting_changed.connect(_reload_settings)
