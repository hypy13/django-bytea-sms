# django-iran-sms

A loosely coupled, extensible Django SMS plugin using the Strategy pattern for Iranian SMS providers.

## Features

- **Strategy & Plugin Architecture**: Clean `BaseSmsProvider` interface + `SmsProviderRegistry` supporting built-in providers, `IRAN_SMS["EXTRA_PROVIDERS"]`, and Python `entry_points` (`django_iran_sms.providers`).
- **Built-in Providers**:
  - `bytea_sms` (بایتا اس‌ام‌اس — Bytea Club SMS Gateway at `https://bytea.ir/`)
  - `kavenegar` (کاوه‌نگار)
- **Admin-Configured Endpoints & Encrypted Secrets**: Configure tokens/API keys, base URLs, send/pattern/status endpoints, headers, and sender lines directly in Django Admin. Secrets are encrypted at rest via `MultiFernet` (AES-128-CBC + HMAC-SHA256) and masked in Admin forms.
- **Message History & Audit Log**: Every SMS attempt is stored in `SmsMessage` with an append-only `SmsMessageEvent` timeline.
- **Outer-Project Referenceability & Async Hook**: Messages link to any model via `GenericForeignKey` (`related_object`) + `external_reference`, optional `SmsTargetMixin`, Django signals (`sms_queued`, `sms_sent`, `sms_delivered`, `sms_failed`), and a pluggable `ASYNC_DISPATCHER` setting for Celery workers.

## Quick Start

1. Add `django_iran_sms` (after `django.contrib.contenttypes`) to `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    ...,
    "django.contrib.contenttypes",
    "django_iran_sms",
]
```

2. Run migrations:

```bash
python manage.py migrate
```

3. Send a plain or pattern SMS:

```python
from django_iran_sms.services import SmsService

SmsService.send_sms(
    recipient="09123456789",
    message="سفارش شما ثبت شد.",
)

SmsService.send_pattern(
    recipient="09123456789",
    pattern_code="otp-login",
    tokens={"code": "123456"},
    is_sensitive=True,
)
```

## Bytea Club SMS Gateway (`bytea_sms`)

`ByteaSmsProvider` targets `https://bytea.ir` using the `x-api-key` header (either encrypted in Django Admin or via the server-side `BYTEA_SMS_API_KEY` environment variable — never exposed to browser code or logged):

- **OTP SMS**: `SmsService.send_otp("09123456789", "123456")` or `SmsService.send_pattern(..., tokens={"code": "123456"}, is_sensitive=True)` posts `{recipient, isOtp: true, otpCode}` (4–6 digits, without `message`) to `/api/sms-gateway/send`.
- **Normal SMS**: `SmsService.send_sms("09123456789", "...")` posts `{recipient, message, isOtp: false}` (max 4096 chars, without `otpCode`) to `/api/sms-gateway/send`. A `201` response means queued, not delivered.
- **SMS Status**: `SmsService.check_delivery_status(sms_message)` calls `GET /api/sms-gateway/status/{id}` with the message UUID (`SENT` indicates sent by device, not a recipient delivery receipt).
- **Device Status**: `SmsService.check_device_status()` calls `GET /api/sms-gateway/device-status` to report `online`, `connected_devices`, and `supports_multiple_devices`.
- **Customer Purchase Summaries**: `SmsService.sync_customer_purchase_summaries(source_id=..., source_updated_at=..., customers=...)` validates and batches 1–100 unique customers per request to `/api/sms-gateway/customer-purchase-summaries/import` with a shared timezone-aware `sourceUpdatedAt`, and only calls `/complete` after every batch succeeds.
- **No Duplicate SMS on Ambiguous Timeouts**: `POST` requests do not blindly retry on `TimeoutError` or HTTP `504` (raising non-retryable `SmsProviderAPIError`).

## Extending with Custom Providers

Subclass `BaseSmsProvider` and register via `IRAN_SMS["EXTRA_PROVIDERS"]` or an entry point under `django_iran_sms.providers`:

```python
from django_iran_sms.providers.base import BaseSmsProvider, ProviderField, SmsDispatchContext, SmsSendResult

class MySmsProvider(BaseSmsProvider):
    code = "my_sms"
    name = "My SMS"
    default_title = "سرویس پیامک اختصاصی"
    config_schema = (
        ProviderField(name="api_key", label="کلید API", field_type="password", secret=True, required=True),
        ProviderField(name="base_url", label="نشانی پایه", field_type="url", required=True, default="https://sms.example.ir"),
    )

    def send_plain(self, *, config, context: SmsDispatchContext) -> SmsSendResult:
        ...
```
