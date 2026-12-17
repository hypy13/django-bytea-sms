"""Django application configuration for django-iran-sms."""

from django.apps import AppConfig


class DjangoIranSmsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "django_iran_sms"
    verbose_name = "پیامک ایران"

    def ready(self) -> None:
        from . import checks as _checks  # noqa: F401
        from .providers.registry import sms_provider_registry

        sms_provider_registry.autodiscover()
