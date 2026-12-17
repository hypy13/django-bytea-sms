"""Tests for SmsService orchestration, audit events, GenericForeignKey, async hooks, and signals."""

from unittest.mock import patch

from django.test import TestCase, override_settings

from django_iran_sms.exceptions import SmsConfigurationError, SmsValidationError
from django_iran_sms.models import SmsMessage, SmsMessageEvent, SmsProviderConfig
from django_iran_sms.providers.base import SmsSendResult, SmsStatusResult
from django_iran_sms.services import SmsService
from django_iran_sms.signals import sms_delivered, sms_failed, sms_queued, sms_sent
from tests.models import SampleOrder

DISPATCHED_IDS = []


def _fake_async_dispatcher(message_id, runtime_payload=None):
    DISPATCHED_IDS.append((message_id, runtime_payload))


class SmsServiceAndHistoryTests(TestCase):
    def setUp(self):
        DISPATCHED_IDS.clear()
        self.bytea = SmsProviderConfig.objects.get(slug="bytea-sms")
        self.bytea.set_config(
            {
                "api_key": "bytea-live-token",
                "base_url": "https://club.bytea.ir",
                "send_endpoint": "/api/v1/sms/send",
                "pattern_endpoint": "/api/v1/sms/pattern",
                "status_endpoint": "/api/v1/sms/status",
                "sender_number": "30001000",
                "dry_run": False,
            }
        )
        self.bytea.is_active = True
        self.bytea.is_default = True
        self.bytea.save()

    def test_sync_send_records_history_generic_fk_and_emits_signal(self):
        order = SampleOrder.objects.create(order_number="ORD-SMS-1")
        events_captured = []

        def on_sent(sender, sms_message, send_result, **kwargs):
            events_captured.append((sms_message.tracking_code, send_result.provider_message_id))

        sms_sent.connect(on_sent)
        self.addCleanup(sms_sent.disconnect, on_sent)

        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.send_plain",
            return_value=SmsSendResult(
                accepted=True,
                provider_message_id="prov-101",
                status="sent",
                response_code="200",
                message="OK",
                raw_response={"api_key": "should-be-masked", "id": "prov-101"},
            ),
        ), self.captureOnCommitCallbacks(execute=True):
            msg = SmsService.send_sms(
                recipient="+98 912 111 2233",
                message="سفارش شما ثبت شد.",
                related_object=order,
                external_reference=order.order_number,
            )

        self.assertEqual(msg.status, SmsMessage.Status.SENT)
        self.assertEqual(msg.recipient, "09121112233")
        self.assertEqual(msg.provider_message_id, "prov-101")
        self.assertEqual(order.latest_sms_message.pk, msg.pk)
        self.assertEqual(events_captured, [(msg.tracking_code, "prov-101")])

        event_types = list(msg.events.values_list("event_type", flat=True))
        self.assertEqual(
            event_types,
            [
                SmsMessageEvent.EventType.CREATED,
                SmsMessageEvent.EventType.DISPATCHED,
                SmsMessageEvent.EventType.SENT,
            ],
        )
        sent_event = msg.events.get(event_type=SmsMessageEvent.EventType.SENT)
        self.assertNotIn("should-be-masked", str(sent_event.payload))

    def test_sensitive_pattern_masks_otp_in_db_while_passing_plaintext_to_provider(self):
        captured_tokens = {}

        def fake_send_pattern(self, *, config, context):
            captured_tokens.update(context.tokens)
            return SmsSendResult(accepted=True, provider_message_id="otp-55", status="sent")

        with patch("django_iran_sms.providers.bytea_sms.ByteaSmsProvider.send_pattern", new=fake_send_pattern):
            msg = SmsService.send_pattern(
                recipient="09123456789",
                pattern_code="login-otp",
                tokens={"code": "654321"},
                is_sensitive=True,
            )

        self.assertEqual(captured_tokens, {"code": "654321"})
        msg.refresh_from_db()
        self.assertNotIn("654321", str(msg.template_tokens))

    @override_settings(IRAN_SMS={"ASYNC_DISPATCHER": "tests.test_services_and_history._fake_async_dispatcher"})
    def test_async_dispatch_queues_message_and_runs_dispatcher_on_commit(self):
        queued = []

        def on_queued(sender, sms_message, **kwargs):
            queued.append(sms_message.pk)

        sms_queued.connect(on_queued)
        self.addCleanup(sms_queued.disconnect, on_queued)

        with self.captureOnCommitCallbacks(execute=True):
            msg = SmsService.send_pattern(
                recipient="09120001122",
                pattern_code="otp",
                tokens={"code": "778899"},
                is_sensitive=True,
                async_dispatch=True,
            )

        self.assertEqual(msg.status, SmsMessage.Status.QUEUED)
        self.assertEqual(queued, [msg.pk])
        self.assertEqual(len(DISPATCHED_IDS), 1)
        self.assertEqual(DISPATCHED_IDS[0][0], str(msg.id))
        self.assertEqual(DISPATCHED_IDS[0][1]["tokens"], {"code": "778899"})

    def test_check_delivery_status_updates_message_and_emits_delivered(self):
        msg = SmsMessage.objects.create(
            provider_config=self.bytea,
            provider_code="bytea_sms",
            recipient="09123456789",
            body="سلام",
            status=SmsMessage.Status.SENT,
            provider_message_id="prov-202",
        )
        delivered = []

        def on_delivered(sender, sms_message, status_result, **kwargs):
            delivered.append(sms_message.pk)

        sms_delivered.connect(on_delivered)
        self.addCleanup(sms_delivered.disconnect, on_delivered)

        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.check_status",
            return_value=SmsStatusResult(status="delivered", delivered=True, response_code="10", message="تحویل شد"),
        ), self.captureOnCommitCallbacks(execute=True):
            updated = SmsService.check_delivery_status(msg)

        self.assertEqual(updated.status, SmsMessage.Status.DELIVERED)
        self.assertIsNotNone(updated.delivered_at)
        self.assertEqual(delivered, [msg.pk])

    def test_invalid_mobile_or_missing_active_provider_raises(self):
        with self.assertRaises(SmsValidationError):
            SmsService.send_sms("invalid-phone", "سلام")

        SmsProviderConfig.objects.update(is_active=False)
        with self.assertRaises(SmsConfigurationError):
            SmsService.send_sms("09123456789", "سلام")

    def test_provider_failure_records_failed_status_and_emits_signal(self):
        failed = []

        def on_failed(sender, sms_message, reason, **kwargs):
            failed.append((sms_message.pk, reason))

        sms_failed.connect(on_failed)
        self.addCleanup(sms_failed.disconnect, on_failed)

        from django_iran_sms.exceptions import SmsProviderAPIError

        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.send_plain",
            side_effect=SmsProviderAPIError("اعتبار کافی نیست", status_code=402),
        ):
            msg = SmsService.send_sms("09123456789", "سلام")

        self.assertEqual(msg.status, SmsMessage.Status.FAILED)
        self.assertIn("اعتبار کافی نیست", msg.failure_reason)
        self.assertEqual(failed[0][0], msg.pk)

    def test_retryable_error_persists_attempts_and_retried_event_before_raising(self):
        from django_iran_sms.exceptions import SmsRetryableError

        msg = SmsMessage.objects.create(
            provider_config=self.bytea,
            provider_code="bytea_sms",
            recipient="09123456789",
            body="تست",
            status=SmsMessage.Status.QUEUED,
        )
        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.send_plain",
            side_effect=SmsRetryableError("503 Busy", status_code=503),
        ):
            with self.assertRaises(SmsRetryableError):
                SmsService.dispatch_message(msg.id, raise_retryable=True)

        msg.refresh_from_db()
        self.assertEqual(msg.attempts_count, 1)
        self.assertEqual(msg.status, SmsMessage.Status.QUEUED)
        self.assertTrue(msg.events.filter(event_type=SmsMessageEvent.EventType.RETRIED).exists())

    def test_send_otp_masks_code_and_dispatches_via_provider(self):
        captured = {}

        def fake_send_pattern(self, *, config, context):
            captured["tokens"] = dict(context.tokens)
            return SmsSendResult(
                accepted=True,
                provider_message_id="33333333-3333-4333-8333-333333333333",
                status="queued",
                response_code="PENDING",
            )

        with patch("django_iran_sms.providers.bytea_sms.ByteaSmsProvider.send_pattern", new=fake_send_pattern):
            msg = SmsService.send_otp("09123456789", "۴۵۶۷۸۹")

        self.assertEqual(captured["tokens"], {"code": "456789"})
        self.assertTrue(msg.is_sensitive)
        self.assertNotIn("456789", str(msg.template_tokens))

    def test_service_device_status_and_purchase_summary_sync(self):
        from datetime import datetime, timezone
        from django_iran_sms.providers.base import (
            PurchaseSummarySnapshotResult,
            SmsDeviceStatusResult,
        )

        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.check_device_status",
            return_value=SmsDeviceStatusResult(online=True, connected_devices=1, project_id="proj-1"),
        ):
            device_res = SmsService.check_device_status(provider_slug="bytea-sms")
        self.assertTrue(device_res.online)
        self.assertEqual(device_res.connected_devices, 1)

        ts = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
        with patch(
            "django_iran_sms.providers.bytea_sms.ByteaSmsProvider.sync_customer_purchase_summaries",
            return_value=PurchaseSummarySnapshotResult(
                source_id="store-1",
                source_updated_at=ts.isoformat(),
                total_customers=1,
                batches_sent=1,
                accepted=1,
                skipped=0,
                completed=True,
            ),
        ):
            sync_res = SmsService.sync_customer_purchase_summaries(
                source_id="store-1",
                source_updated_at=ts,
                customers=[{"phone": "09123456789", "completedCount": 0, "totals": {}}],
                provider_slug="bytea-sms",
            )
        self.assertTrue(sync_res.completed)
        self.assertEqual(sync_res.accepted, 1)
