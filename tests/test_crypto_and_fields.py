"""Tests for MultiFernet encryption, EncryptedJSONField, and payload sanitization."""

from django.test import SimpleTestCase, TestCase, override_settings

from django_iran_sms.crypto import decrypt_json, encrypt_json, mask_secret, sanitize_payload
from django_iran_sms.exceptions import SmsConfigurationError
from django_iran_sms.models import SmsProviderConfig


class CryptoAndFieldTests(SimpleTestCase):
    def test_encrypt_decrypt_roundtrip_and_key_rotation(self):
        with override_settings(IRAN_SMS={"ENCRYPTION_KEY": "old-secret-key-material"}):
            ciphertext = encrypt_json({"api_key": "sms_api_secret_1234"})
            self.assertTrue(ciphertext.startswith("v1:"))
            self.assertNotIn("sms_api_secret_1234", ciphertext)

        with override_settings(IRAN_SMS={"ENCRYPTION_KEY": ["new-secret-key-material", "old-secret-key-material"]}):
            self.assertEqual(decrypt_json(ciphertext), {"api_key": "sms_api_secret_1234"})

    def test_corrupt_ciphertext_raises_configuration_error(self):
        with self.assertRaises(SmsConfigurationError):
            decrypt_json("v1:not-valid-fernet-token")

    def test_mask_secret_and_sanitize_payload(self):
        self.assertEqual(mask_secret("sms_api_secret_1234"), "•••••••••••••••1234")
        sanitized = sanitize_payload(
            {
                "api_key": "super-secret-token",
                "Authorization": "Bearer abcdefgh",
                "nested": {"token": "99887766"},
                "message_id": "msg-42",
            }
        )
        self.assertNotIn("super-secret-token", str(sanitized))
        self.assertNotIn("abcdefgh", str(sanitized))
        self.assertNotIn("99887766", str(sanitized))
        self.assertEqual(sanitized["message_id"], "msg-42")


class EncryptedFieldPersistenceTests(TestCase):
    def test_credentials_are_encrypted_at_rest_in_database(self):
        cfg = SmsProviderConfig.objects.get(slug="bytea-sms")
        cfg.set_config(
            {
                "api_key": "bytea_secret_9876",
                "base_url": "https://club.bytea.ir",
                "send_endpoint": "/api/v1/sms/send",
            }
        )
        cfg.save()

        raw_row = SmsProviderConfig.objects.filter(pk=cfg.pk).values_list("encrypted_credentials", flat=True).get()
        # ORM returns decrypted dict; verify round-trip and raw SQL ciphertext
        self.assertEqual(raw_row["api_key"], "bytea_secret_9876")

        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT encrypted_credentials FROM django_iran_sms_smsproviderconfig WHERE id = %s",
                [cfg.pk],
            )
            db_value = cursor.fetchone()[0]
        self.assertTrue(str(db_value).startswith("v1:"))
        self.assertNotIn("bytea_secret_9876", str(db_value))
