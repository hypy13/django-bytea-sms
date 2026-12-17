"""Migrate placeholder Bytea SMS endpoints and auth header to official Bytea Club defaults."""

from django.db import migrations

OFFICIAL_BYTEA_SETTINGS = {
    "base_url": "https://bytea.ir",
    "send_endpoint": "/api/sms-gateway/send",
    "pattern_endpoint": "/api/sms-gateway/send",
    "status_endpoint": "/api/sms-gateway/status/{id}",
    "device_status_endpoint": "/api/sms-gateway/device-status",
    "purchase_summaries_import_endpoint": "/api/sms-gateway/customer-purchase-summaries/import",
    "purchase_summaries_complete_endpoint": "/api/sms-gateway/customer-purchase-summaries/complete",
    "auth_header": "x-api-key",
    "auth_prefix": "",
}


def update_bytea_defaults(apps, schema_editor):
    SmsProviderConfig = apps.get_model("django_iran_sms", "SmsProviderConfig")
    db_alias = schema_editor.connection.alias
    for cfg in SmsProviderConfig.objects.using(db_alias).filter(provider="bytea_sms"):
        pub = dict(cfg.public_settings or {})
        changed = False
        if pub.get("base_url") in (None, "", "https://club.bytea.ir"):
            pub["base_url"] = OFFICIAL_BYTEA_SETTINGS["base_url"]
            changed = True
        if pub.get("send_endpoint") in (None, "", "/api/v1/sms/send"):
            pub["send_endpoint"] = OFFICIAL_BYTEA_SETTINGS["send_endpoint"]
            changed = True
        if pub.get("pattern_endpoint") in (None, "", "/api/v1/sms/pattern"):
            pub["pattern_endpoint"] = OFFICIAL_BYTEA_SETTINGS["pattern_endpoint"]
            changed = True
        if pub.get("status_endpoint") in (None, "", "/api/v1/sms/status"):
            pub["status_endpoint"] = OFFICIAL_BYTEA_SETTINGS["status_endpoint"]
            changed = True
        if not pub.get("device_status_endpoint"):
            pub["device_status_endpoint"] = OFFICIAL_BYTEA_SETTINGS["device_status_endpoint"]
            changed = True
        if not pub.get("purchase_summaries_import_endpoint"):
            pub["purchase_summaries_import_endpoint"] = OFFICIAL_BYTEA_SETTINGS[
                "purchase_summaries_import_endpoint"
            ]
            changed = True
        if not pub.get("purchase_summaries_complete_endpoint"):
            pub["purchase_summaries_complete_endpoint"] = OFFICIAL_BYTEA_SETTINGS[
                "purchase_summaries_complete_endpoint"
            ]
            changed = True
        if pub.get("auth_header") in (None, "", "Authorization") and pub.get("auth_prefix") in (
            None,
            "",
            "Bearer",
        ):
            pub["auth_header"] = OFFICIAL_BYTEA_SETTINGS["auth_header"]
            pub["auth_prefix"] = OFFICIAL_BYTEA_SETTINGS["auth_prefix"]
            changed = True
        if changed:
            cfg.public_settings = pub
            cfg.save(update_fields=("public_settings", "updated_at"))


class Migration(migrations.Migration):
    dependencies = [
        ("django_iran_sms", "0002_seed_default_providers"),
    ]

    operations = [
        migrations.RunPython(update_bytea_defaults, migrations.RunPython.noop),
    ]
