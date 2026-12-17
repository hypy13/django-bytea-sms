"""Tests for SMS provider strategies, registry extensibility, and validators."""

from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

from django_iran_sms.exceptions import SmsProviderAPIError, SmsRetryableError
from django_iran_sms.models import SmsProviderConfig
from django_iran_sms.providers.base import BaseSmsProvider, SmsDispatchContext, SmsSendResult, default_http_request
from django_iran_sms.providers.bytea_sms import ByteaSmsProvider
from django_iran_sms.providers.kavenegar import KavenegarProvider
from django_iran_sms.providers.registry import SmsProviderRegistry, get_sms_provider
from django_iran_sms.providers.validators import validate_iran_mobile


class CustomSmsPluginProvider(BaseSmsProvider):
    code = "custom_sms"
    name = "Custom SMS"
    default_title = "سرویس پیامک سفارشی"

    def send_plain(self, *, config, context: SmsDispatchContext) -> SmsSendResult:
        return SmsSendResult(accepted=True, provider_message_id="custom-99", status="sent")


class RegistryAndValidatorTests(TestCase):
    def test_default_seeded_providers_are_inactive_until_configured(self):
        providers = {cfg.slug: cfg for cfg in SmsProviderConfig.objects.all()}
        self.assertIn("bytea-sms", providers)
        self.assertIn("kavenegar", providers)
        self.assertFalse(providers["bytea-sms"].is_active)
        self.assertTrue(providers["bytea-sms"].is_default)
        self.assertFalse(providers["kavenegar"].is_active)

    @override_settings(
        IRAN_SMS={"EXTRA_PROVIDERS": ["tests.test_providers_and_registry.CustomSmsPluginProvider"]}
    )
    def test_extra_provider_plugin_registration(self):
        provider = get_sms_provider("custom_sms")
        self.assertIsNotNone(provider)
        self.assertEqual(provider.default_title, "سرویس پیامک سفارشی")

    def test_entrypoint_discovery_loads_external_plugin(self):
        fake_ep = MagicMock()
        fake_ep.name = "custom_ep"
        fake_ep.load.return_value = CustomSmsPluginProvider

        reg = SmsProviderRegistry()
        with patch("django_iran_sms.providers.registry.entry_points", return_value=[fake_ep]):
            reg.autodiscover()
        self.assertIsNotNone(reg.get("custom_sms"))

    def test_iran_mobile_validation_and_normalization(self):
        self.assertEqual(validate_iran_mobile("۰۹۱۲-۳۴۵-۶۷۸۹"), "09123456789")
        self.assertEqual(validate_iran_mobile("+989123456789"), "09123456789")
        self.assertEqual(validate_iran_mobile("00989123456789"), "09123456789")
        self.assertEqual(validate_iran_mobile("9123456789"), "09123456789")
        with self.assertRaises(ValueError):
            validate_iran_mobile("12345")


class ProviderStrategyTests(SimpleTestCase):
    def test_bytea_sms_plain_and_pattern_requests_use_admin_endpoints_and_headers(self):
        calls = []

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {"success": True, "data": {"message_id": "bytea-msg-1"}, "code": "200"}

        provider = ByteaSmsProvider(http_request=fake_http)
        config = {
            "api_key": "tok-123",
            "base_url": "https://club.bytea.ir",
            "send_endpoint": "/custom/send",
            "pattern_endpoint": "/custom/pattern",
            "auth_header": "X-API-Key",
            "auth_prefix": "",
            "sender_number": "30001234",
            "dry_run": False,
        }

        plain_res = provider.send(
            config=config,
            context=SmsDispatchContext(recipient="09123456789", message="سلام", tracking_code="ISMS-1"),
        )
        self.assertTrue(plain_res.accepted)
        self.assertEqual(plain_res.provider_message_id, "bytea-msg-1")
        self.assertEqual(calls[0][1], "https://club.bytea.ir/custom/send")
        self.assertEqual(calls[0][2]["headers"]["X-API-Key"], "tok-123")
        self.assertEqual(calls[0][2]["json_body"]["sender"], "30001234")

        pattern_res = provider.send(
            config=config,
            context=SmsDispatchContext(
                recipient="09123456789",
                message_type="pattern",
                pattern_code="otp-1",
                tokens={"code": "9876"},
            ),
        )
        self.assertTrue(pattern_res.accepted)
        self.assertEqual(calls[1][1], "https://club.bytea.ir/custom/pattern")
        self.assertEqual(calls[1][2]["json_body"]["pattern"], "otp-1")
        self.assertEqual(calls[1][2]["json_body"]["tokens"], {"code": "9876"})

    def test_kavenegar_plain_and_lookup_requests(self):
        calls = []

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {"return": {"status": 200, "message": "تایید شد"}, "entries": [{"messageid": 778899}]}

        provider = KavenegarProvider(http_request=fake_http)
        config = {
            "api_key": "KAV-SECRET",
            "base_url": "https://api.kavenegar.com/v1",
            "send_endpoint": "/{api_key}/sms/send.json",
            "lookup_endpoint": "/{api_key}/verify/lookup.json",
            "sender_number": "2000500666",
            "dry_run": False,
        }

        plain_res = provider.send(
            config=config,
            context=SmsDispatchContext(recipient="09123456789", message="سفارش ثبت شد"),
        )
        self.assertEqual(plain_res.provider_message_id, "778899")
        self.assertEqual(calls[0][1], "https://api.kavenegar.com/v1/KAV-SECRET/sms/send.json")
        self.assertEqual(calls[0][2]["form_body"]["receptor"], "09123456789")

        lookup_res = provider.send(
            config=config,
            context=SmsDispatchContext(
                recipient="09123456789",
                message_type="pattern",
                pattern_code="verify-otp",
                tokens={"code": "456123"},
            ),
        )
        self.assertTrue(lookup_res.accepted)
        self.assertEqual(calls[1][1], "https://api.kavenegar.com/v1/KAV-SECRET/verify/lookup.json")
        self.assertEqual(calls[1][2]["form_body"]["template"], "verify-otp")
        self.assertEqual(calls[1][2]["form_body"]["token"], "456123")

    def test_dry_run_skips_http_call(self):
        called = False

        def fail_if_called(*args, **kwargs):
            nonlocal called
            called = True
            return 200, {}

        provider = ByteaSmsProvider(http_request=fail_if_called)
        res = provider.send(
            config={"dry_run": True},
            context=SmsDispatchContext(recipient="09123456789", message="تست", tracking_code="ISMS-DRY"),
        )
        self.assertFalse(called)
        self.assertTrue(res.accepted)
        self.assertEqual(res.status, "dry_run")

    def test_validate_config_requires_api_key_when_complete(self):
        provider = ByteaSmsProvider()
        with self.assertRaises(ValidationError) as ctx:
            provider.validate_config({"api_key": "", "base_url": "https://club.bytea.ir"}, require_complete=True)
        self.assertIn("api_key", ctx.exception.message_dict)

    def test_http_5xx_raises_retryable_error_and_4xx_raises_api_error(self):
        err_503 = HTTPError("https://club.bytea.ir/api/v1/sms/send", 503, "Service Unavailable", {}, None)
        err_503.read = lambda: b'{"message": "busy"}'
        with patch("django_iran_sms.providers.base.urlopen", side_effect=err_503):
            with self.assertRaises(SmsRetryableError):
                default_http_request("POST", "https://club.bytea.ir/api/v1/sms/send", json_body={})

        err_400 = HTTPError("https://club.bytea.ir/api/v1/sms/send", 400, "Bad Request", {}, None)
        err_400.read = lambda: b'{"message": "invalid"}'
        with patch("django_iran_sms.providers.base.urlopen", side_effect=err_400):
            with self.assertRaises(SmsProviderAPIError) as ctx:
                default_http_request("POST", "https://club.bytea.ir/api/v1/sms/send", json_body={})
            self.assertFalse(ctx.exception.retryable)
