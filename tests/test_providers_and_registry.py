"""Tests for SMS provider strategies, registry extensibility, and validators."""

import os
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

from django_iran_sms.exceptions import SmsProviderAPIError, SmsRetryableError, SmsValidationError
from django_iran_sms.models import SmsProviderConfig
from django_iran_sms.providers.base import (
    BaseSmsProvider,
    CustomerPurchaseSummary,
    SmsDispatchContext,
    SmsSendResult,
    default_http_request,
)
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
            return 201, {
                "id": "11111111-1111-4111-8111-111111111111",
                "projectId": "proj-1",
                "status": "PENDING",
                "createdAt": "2026-12-17T10:00:00+03:30",
            }

        provider = ByteaSmsProvider(http_request=fake_http)
        config = {
            "api_key": "tok-123",
            "base_url": "https://bytea.ir",
            "send_endpoint": "/api/sms-gateway/send",
            "pattern_endpoint": "/api/sms-gateway/send",
            "auth_header": "x-api-key",
            "auth_prefix": "",
            "dry_run": False,
        }

        plain_res = provider.send(
            config=config,
            context=SmsDispatchContext(recipient="09123456789", message="سلام", tracking_code="ISMS-1"),
        )
        self.assertTrue(plain_res.accepted)
        self.assertEqual(plain_res.status, "queued")
        self.assertEqual(plain_res.provider_message_id, "11111111-1111-4111-8111-111111111111")
        self.assertEqual(calls[0][1], "https://bytea.ir/api/sms-gateway/send")
        self.assertEqual(calls[0][2]["headers"]["x-api-key"], "tok-123")
        self.assertEqual(
            calls[0][2]["json_body"],
            {"recipient": "09123456789", "message": "سلام", "isOtp": False},
        )
        self.assertNotIn("otpCode", calls[0][2]["json_body"])

        pattern_res = provider.send(
            config=config,
            context=SmsDispatchContext(
                recipient="09123456789",
                message="ignored",
                message_type="pattern",
                pattern_code="otp-1",
                tokens={"code": "9876"},
            ),
        )
        self.assertTrue(pattern_res.accepted)
        self.assertEqual(pattern_res.status, "queued")
        self.assertEqual(calls[1][1], "https://bytea.ir/api/sms-gateway/send")
        self.assertEqual(
            calls[1][2]["json_body"],
            {"recipient": "09123456789", "isOtp": True, "otpCode": "9876"},
        )
        self.assertNotIn("message", calls[1][2]["json_body"])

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
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BYTEA_SMS_API_KEY", None)
            with self.assertRaises(ValidationError) as ctx:
                provider.validate_config({"api_key": "", "base_url": "https://bytea.ir"}, require_complete=True)
            self.assertIn("api_key", ctx.exception.message_dict)

    def test_bytea_env_api_key_fallback_does_not_leak_into_cleaned_config(self):
        calls = []

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {
                "projectId": "proj-1",
                "online": True,
                "connectedDevices": 2,
                "supportsMultipleDevices": True,
            }

        provider = ByteaSmsProvider(http_request=fake_http)
        with patch.dict(os.environ, {"BYTEA_SMS_API_KEY": "env-secret-key"}, clear=False):
            cleaned = provider.validate_config({"api_key": "", "base_url": "https://bytea.ir"}, require_complete=True)
            self.assertEqual(cleaned["api_key"], "")
            res = provider.check_device_status(config={"base_url": "https://bytea.ir"})

        self.assertTrue(res.online)
        self.assertEqual(res.connected_devices, 2)
        self.assertTrue(res.supports_multiple_devices)
        self.assertEqual(res.project_id, "proj-1")
        self.assertEqual(calls[0][0], "GET")
        self.assertEqual(calls[0][1], "https://bytea.ir/api/sms-gateway/device-status")
        self.assertEqual(calls[0][2]["headers"]["x-api-key"], "env-secret-key")

    def test_bytea_validation_for_otp_and_normal_message_limits(self):
        provider = ByteaSmsProvider(http_request=lambda *a, **kw: (201, {"id": "uuid-1", "status": "PENDING"}))
        cfg = {"api_key": "tok", "base_url": "https://bytea.ir"}

        with self.assertRaises(SmsValidationError):
            provider.send(config=cfg, context=SmsDispatchContext(recipient="09123456789", message="x" * 4097))

        for bad_otp in ("", "123", "1234567", "12ab"):
            with self.assertRaises(SmsValidationError):
                provider.send(
                    config=cfg,
                    context=SmsDispatchContext(
                        recipient="09123456789",
                        message_type="pattern",
                        pattern_code="otp",
                        tokens={"code": bad_otp},
                    ),
                )

    def test_bytea_status_check_uses_uuid_path_and_treats_sent_as_not_delivered(self):
        calls = []

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return 200, {
                "id": "22222222-2222-4222-8222-222222222222",
                "projectId": "proj-1",
                "status": "SENT",
                "errorMessage": None,
                "retryCount": 0,
                "createdAt": "2026-12-17T10:00:00+03:30",
                "sentAt": "2026-12-17T10:00:05+03:30",
            }

        provider = ByteaSmsProvider(http_request=fake_http)
        cfg = {"api_key": "tok", "base_url": "https://bytea.ir"}

        with self.assertRaises(SmsValidationError):
            provider.check_status(config=cfg, provider_message_id="not-a-uuid")

        res = provider.check_status(config=cfg, provider_message_id="22222222-2222-4222-8222-222222222222")
        self.assertEqual(res.status, "sent")
        self.assertFalse(res.delivered)
        self.assertEqual(res.response_code, "SENT")
        self.assertEqual(calls[0][1], "https://bytea.ir/api/sms-gateway/status/22222222-2222-4222-8222-222222222222")
        self.assertIsNone(calls[0][2].get("json_body"))

    def test_bytea_customer_purchase_summaries_batch_and_snapshot_completion(self):
        calls = []

        def fake_http(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/import"):
                return 201, {"accepted": len(kwargs["json_body"]["customers"]), "skipped": 0}
            return 200, {"completed": True}

        provider = ByteaSmsProvider(http_request=fake_http)
        cfg = {"api_key": "tok", "base_url": "https://bytea.ir"}
        snapshot_ts = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
        customers = [
            CustomerPurchaseSummary(
                phone="+989121112233",
                first_name="علی",
                last_name="رضایی",
                completed_count=3,
                first_completed_at=datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc),
                last_completed_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
                totals={"IRR": Decimal("1500000.00")},
            ),
            CustomerPurchaseSummary(
                phone="09129998877",
                completed_count=0,
                totals={},
            ),
        ]

        res = provider.sync_customer_purchase_summaries(
            config=cfg,
            source_id="millerjan-store",
            source_updated_at=snapshot_ts,
            customers=customers,
            batch_size=1,
        )
        self.assertTrue(res.completed)
        self.assertEqual(res.batches_sent, 2)
        self.assertEqual(res.accepted, 2)
        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0][1].endswith("/customer-purchase-summaries/import"))
        self.assertTrue(calls[1][1].endswith("/customer-purchase-summaries/import"))
        self.assertTrue(calls[2][1].endswith("/customer-purchase-summaries/complete"))
        self.assertEqual(calls[0][2]["json_body"]["sourceUpdatedAt"], calls[1][2]["json_body"]["sourceUpdatedAt"])
        self.assertEqual(calls[0][2]["json_body"]["sourceUpdatedAt"], calls[2][2]["json_body"]["sourceUpdatedAt"])
        self.assertEqual(calls[0][2]["json_body"]["customers"][0]["totals"], {"IRR": "1500000.00"})
        self.assertNotIn("firstCompletedAt", calls[1][2]["json_body"]["customers"][0])
        self.assertEqual(calls[1][2]["json_body"]["customers"][0]["totals"], {})

    def test_bytea_customer_purchase_summaries_does_not_complete_partial_snapshot(self):
        calls = []

        def failing_second_batch(method, url, **kwargs):
            calls.append(url)
            if len(calls) == 2:
                raise SmsProviderAPIError("batch 2 failed", status_code=400)
            return 201, {"accepted": 1, "skipped": 0}

        provider = ByteaSmsProvider(http_request=failing_second_batch)
        cfg = {"api_key": "tok", "base_url": "https://bytea.ir"}
        snapshot_ts = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
        customers = [
            CustomerPurchaseSummary(phone="09121112233", completed_count=0, totals={}),
            CustomerPurchaseSummary(phone="09121112234", completed_count=0, totals={}),
        ]

        with self.assertRaises(SmsProviderAPIError):
            provider.sync_customer_purchase_summaries(
                config=cfg,
                source_id="millerjan-store",
                source_updated_at=snapshot_ts,
                customers=customers,
                batch_size=1,
            )
        self.assertEqual(len(calls), 2)
        self.assertFalse(any(url.endswith("/complete") for url in calls))

    def test_bytea_customer_purchase_summaries_rejects_invalid_inputs(self):
        provider = ByteaSmsProvider(http_request=lambda *a, **kw: (201, {"accepted": 1, "skipped": 0}))
        cfg = {"api_key": "tok", "base_url": "https://bytea.ir"}
        tz_ts = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)

        # Naive timestamp rejected
        with self.assertRaises(SmsValidationError):
            provider.import_customer_purchase_summaries(
                config=cfg,
                source_id="store",
                source_updated_at=datetime(2026, 12, 17, 12, 0, 0),
                customers=[{"phone": "09121112233", "completedCount": 0, "totals": {}}],
            )

        # Duplicate phones rejected
        with self.assertRaises(SmsValidationError):
            provider.import_customer_purchase_summaries(
                config=cfg,
                source_id="store",
                source_updated_at=tz_ts,
                customers=[
                    {"phone": "09121112233", "completedCount": 0, "totals": {}},
                    {"phone": "+989121112233", "completedCount": 0, "totals": {}},
                ],
            )

        # Zero completed purchases with non-empty totals rejected
        with self.assertRaises(SmsValidationError):
            provider.import_customer_purchase_summaries(
                config=cfg,
                source_id="store",
                source_updated_at=tz_ts,
                customers=[{"phone": "09121112233", "completedCount": 0, "totals": {"IRR": "100"}}],
            )

    def test_ambiguous_timeout_does_not_raise_retryable_when_retry_on_timeout_is_false(self):
        with patch("django_iran_sms.providers.base.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(SmsProviderAPIError) as ctx:
                default_http_request(
                    "POST",
                    "https://bytea.ir/api/sms-gateway/send",
                    json_body={},
                    retry_on_timeout=False,
                )
            self.assertNotIsInstance(ctx.exception, SmsRetryableError)
            self.assertFalse(ctx.exception.retryable)

        err_504 = HTTPError("https://bytea.ir/api/sms-gateway/send", 504, "Gateway Timeout", {}, None)
        err_504.read = lambda: b'{"message": "timeout"}'
        with patch("django_iran_sms.providers.base.urlopen", side_effect=err_504):
            with self.assertRaises(SmsProviderAPIError) as ctx:
                default_http_request(
                    "POST",
                    "https://bytea.ir/api/sms-gateway/send",
                    json_body={},
                    retry_on_timeout=False,
                )
            self.assertNotIsInstance(ctx.exception, SmsRetryableError)
            self.assertFalse(ctx.exception.retryable)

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
