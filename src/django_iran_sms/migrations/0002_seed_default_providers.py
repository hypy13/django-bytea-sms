"""Seed default SMS provider configurations (inactive until configured in Django Admin)."""

from django.db import migrations


DEFAULT_PROVIDERS = (
    {
        "slug": "bytea-sms",
        "provider": "bytea_sms",
        "title": "بایتا اس‌ام‌اس",
        "is_active": False,
        "is_default": True,
        "sort_order": 1,
        "public_settings": {
            "base_url": "https://bytea.ir",
            "send_endpoint": "/api/sms-gateway/send",
            "pattern_endpoint": "/api/sms-gateway/send",
            "status_endpoint": "/api/sms-gateway/status/{id}",
            "device_status_endpoint": "/api/sms-gateway/device-status",
            "purchase_summaries_import_endpoint": "/api/sms-gateway/customer-purchase-summaries/import",
            "purchase_summaries_complete_endpoint": "/api/sms-gateway/customer-purchase-summaries/complete",
            "auth_header": "x-api-key",
            "auth_prefix": "",
            "sender_number": "",
            "dry_run": False,
            "timeout_seconds": 15,
        },
    },
    {
        "slug": "kavenegar",
        "provider": "kavenegar",
        "title": "کاوه‌نگار",
        "is_active": False,
        "is_default": False,
        "sort_order": 2,
        "public_settings": {
            "base_url": "https://api.kavenegar.com/v1",
            "send_endpoint": "/{api_key}/sms/send.json",
            "lookup_endpoint": "/{api_key}/verify/lookup.json",
            "status_endpoint": "/{api_key}/sms/status.json",
            "sender_number": "",
            "dry_run": False,
            "timeout_seconds": 15,
        },
    },
)


def seed_default_providers(apps, schema_editor):
    SmsProviderConfig = apps.get_model("django_iran_sms", "SmsProviderConfig")
    db_alias = schema_editor.connection.alias
    for item in DEFAULT_PROVIDERS:
        SmsProviderConfig.objects.using(db_alias).get_or_create(
            slug=item["slug"],
            defaults=item,
        )


def unseed_default_providers(apps, schema_editor):
    SmsProviderConfig = apps.get_model("django_iran_sms", "SmsProviderConfig")
    db_alias = schema_editor.connection.alias
    SmsProviderConfig.objects.using(db_alias).filter(
        slug__in=[item["slug"] for item in DEFAULT_PROVIDERS]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("django_iran_sms", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_default_providers, unseed_default_providers),
    ]
