"""Bytea Club SMS Gateway (https://bytea.ir/) provider strategy.

Implements all Bytea Club SMS Gateway capabilities:
- Transactional OTP SMS (``POST /api/sms-gateway/send`` with ``isOtp=True``)
- Transactional normal SMS (``POST /api/sms-gateway/send`` with ``isOtp=False``)
- Message status check (``GET /api/sms-gateway/status/{id}``)
- Connected device status check (``GET /api/sms-gateway/device-status``)
- Customer purchase summary snapshot import & completion
  (``POST /api/sms-gateway/customer-purchase-summaries/import`` and ``/complete``)
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.exceptions import ValidationError

from ..exceptions import SmsConfigurationError, SmsProviderAPIError, SmsValidationError
from .base import (
    BaseSmsProvider,
    CustomerPurchaseSummary,
    ProviderField,
    PurchaseSummaryImportResult,
    PurchaseSummarySnapshotResult,
    SmsDeviceStatusResult,
    SmsDispatchContext,
    SmsSendResult,
    SmsStatusResult,
    default_http_request,
)
from .validators import (
    validate_base_url,
    validate_endpoint_or_url,
    validate_iran_mobile,
    validate_iso8601_with_timezone,
    validate_otp_code,
)

BYTEA_API_KEY_ENV_VAR = "BYTEA_SMS_API_KEY"
MAX_MESSAGE_LENGTH = 4096
MAX_SOURCE_ID_LENGTH = 100
MAX_CUSTOMER_NAME_LENGTH = 80
MAX_CUSTOMERS_PER_BATCH = 100


class ByteaSmsProvider(BaseSmsProvider):
    """Bytea Club SMS Gateway strategy with Admin-configurable settings and env fallback."""

    code = "bytea_sms"
    name = "Bytea SMS"
    default_title = "بایتا اس‌ام‌اس (Bytea SMS)"
    description = "ارسال پیامک، کد تایید OTP، استعلام وضعیت دستگاه و همگام‌سازی خلاصه خرید مشتریان از طریق Bytea Club (bytea.ir)"
    supports_plain = True
    supports_pattern = True
    supports_status_check = True
    supports_device_status = True
    supports_customer_purchase_summaries = True
    default_active = False
    default_sort_order = 1
    config_schema = (
        ProviderField(
            name="api_key",
            label="کلید API کسب‌وکار",
            field_type="password",
            secret=True,
            required=False,
            help_text=(
                "کلید API دریافتی از Bytea Club (در هدر x-api-key ارسال و به‌صورت رمزنگاری‌شده ذخیره می‌شود). "
                "در صورت خالی بودن، از متغیر محیطی BYTEA_SMS_API_KEY خوانده می‌شود."
            ),
        ),
        ProviderField(
            name="base_url",
            label="نشانی پایه سرویس (Base URL)",
            field_type="url",
            secret=False,
            required=True,
            default="https://bytea.ir",
            validator=validate_base_url,
            help_text="نشانی پایه وب‌سرویس Bytea Club (پیش‌فرض: https://bytea.ir).",
        ),
        ProviderField(
            name="send_endpoint",
            label="مسیر ارسال پیامک و OTP",
            field_type="text",
            secret=False,
            required=True,
            default="/api/sms-gateway/send",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای ارسال پیامک متنی و OTP.",
        ),
        ProviderField(
            name="pattern_endpoint",
            label="مسیر ارسال پیامک OTP",
            field_type="text",
            secret=False,
            required=False,
            default="/api/sms-gateway/send",
            validator=validate_endpoint_or_url,
            help_text="در Bytea Club ارسال OTP نیز از مسیر /api/sms-gateway/send با isOtp=true انجام می‌شود.",
        ),
        ProviderField(
            name="status_endpoint",
            label="مسیر استعلام وضعیت پیامک",
            field_type="text",
            secret=False,
            required=False,
            default="/api/sms-gateway/status/{id}",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای بررسی وضعیت پیامک (شامل جایگاه {id}).",
        ),
        ProviderField(
            name="device_status_endpoint",
            label="مسیر استعلام وضعیت دستگاه‌ها",
            field_type="text",
            secret=False,
            required=False,
            default="/api/sms-gateway/device-status",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای بررسی آنلاین بودن دستگاه‌های متصل.",
        ),
        ProviderField(
            name="purchase_summaries_import_endpoint",
            label="مسیر ارسال دسته‌ای خلاصه خرید مشتریان",
            field_type="text",
            secret=False,
            required=False,
            default="/api/sms-gateway/customer-purchase-summaries/import",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای ارسال خلاصه خرید مشتریان (حداکثر ۱۰۰ مشتری در هر دسته).",
        ),
        ProviderField(
            name="purchase_summaries_complete_endpoint",
            label="مسیر نهایی‌سازی اسنپ‌شات خلاصه خرید",
            field_type="text",
            secret=False,
            required=False,
            default="/api/sms-gateway/customer-purchase-summaries/complete",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای اعلام پایان موفق تمام دسته‌های یک اسنپ‌شات.",
        ),
        ProviderField(
            name="auth_header",
            label="نام هدر احراز هویت",
            field_type="text",
            secret=False,
            required=False,
            default="x-api-key",
            help_text="نام هدر HTTP برای ارسال کلید API (در Bytea Club: x-api-key).",
        ),
        ProviderField(
            name="auth_prefix",
            label="پیشوند توکن هدر",
            field_type="text",
            secret=False,
            required=False,
            default="",
            help_text="پیشوند مقدار هدر در صورت نیاز (برای x-api-key خالی بگذارید).",
        ),
        ProviderField(
            name="sender_number",
            label="شماره خط ارسال‌کننده (اختیاری)",
            field_type="text",
            secret=False,
            required=False,
            default="",
            help_text="برای مستندات داخلی؛ در API بایتا از دستگاه‌های متصل کسب‌وکار ارسال می‌شود.",
        ),
        ProviderField(
            name="dry_run",
            label="حالت آزمایشی (Dry Run)",
            field_type="bool",
            secret=False,
            required=False,
            default=False,
            help_text="در صورت فعال بودن، پیامک بدون ارسال درخواست واقعی فقط در تاریخچه ثبت می‌شود.",
        ),
        ProviderField(
            name="timeout_seconds",
            label="مهلت پاسخ سرویس (ثانیه)",
            field_type="int",
            secret=False,
            required=False,
            default=15,
        ),
    )

    @staticmethod
    def _resolve_api_key(config: dict[str, Any]) -> str:
        configured = str(config.get("api_key") or "").strip()
        if configured:
            return configured
        return str(os.environ.get(BYTEA_API_KEY_ENV_VAR, "") or "").strip()

    def validate_config(self, config: dict[str, Any], *, require_complete: bool = False) -> dict[str, Any]:
        cleaned = super().validate_config(config, require_complete=require_complete)
        if require_complete and not self._resolve_api_key(cleaned):
            raise ValidationError(
                {
                    "api_key": [
                        "کلید API کسب‌وکار در تنظیمات یا متغیر محیطی BYTEA_SMS_API_KEY الزامی است."
                    ]
                }
            )
        return cleaned

    def _build_headers(self, cleaned: dict[str, Any]) -> dict[str, str]:
        header_name = str(cleaned.get("auth_header") or "x-api-key").strip()
        prefix = str(cleaned.get("auth_prefix") or "").strip()
        api_key = self._resolve_api_key(cleaned)
        if not api_key:
            raise SmsConfigurationError(
                "کلید API بایتا تنظیم نشده است (فیلد api_key یا متغیر محیطی BYTEA_SMS_API_KEY)."
            )
        header_value = f"{prefix} {api_key}".strip() if prefix else api_key
        return {header_name: header_value} if header_name and header_value else {}

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int = 15,
        retry_on_timeout: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        kwargs: dict[str, Any] = {
            "json_body": json_body,
            "headers": headers,
            "timeout": timeout,
        }
        if self._http_request is default_http_request:
            kwargs["retry_on_timeout"] = retry_on_timeout
        return self._http_request(method, url, **kwargs)

    @staticmethod
    def _validate_recipient(recipient: str) -> str:
        try:
            return validate_iran_mobile(recipient)
        except ValueError as exc:
            raise SmsValidationError(str(exc)) from exc

    @staticmethod
    def _extract_otp_code(context: SmsDispatchContext) -> str:
        tokens = dict(context.tokens or {})
        raw_code: Any = ""
        for key in ("code", "otpCode", "otp", "token"):
            if key in tokens and str(tokens[key] or "").strip():
                raw_code = tokens[key]
                break
        if not raw_code and len(tokens) == 1:
            raw_code = next(iter(tokens.values()))
        try:
            return validate_otp_code(raw_code)
        except ValueError as exc:
            raise SmsValidationError(str(exc)) from exc

    @staticmethod
    def _build_plain_payload(context: SmsDispatchContext) -> dict[str, Any]:
        recipient = ByteaSmsProvider._validate_recipient(context.recipient)
        message = str(context.message or "").strip()
        if not message:
            raise SmsValidationError("متن پیامک نمی‌تواند خالی باشد.")
        if len(message) > MAX_MESSAGE_LENGTH:
            raise SmsValidationError(
                f"طول متن پیامک نمی‌تواند بیشتر از {MAX_MESSAGE_LENGTH} کاراکتر باشد."
            )
        return {
            "recipient": recipient,
            "message": message,
            "isOtp": False,
        }

    @staticmethod
    def _build_otp_payload(context: SmsDispatchContext) -> dict[str, Any]:
        recipient = ByteaSmsProvider._validate_recipient(context.recipient)
        otp_code = ByteaSmsProvider._extract_otp_code(context)
        return {
            "recipient": recipient,
            "isOtp": True,
            "otpCode": otp_code,
        }

    @staticmethod
    def _parse_send_response(data: dict[str, Any]) -> SmsSendResult:
        if data.get("success") is False:
            message = str(data.get("message") or data.get("error") or "ارسال پیامک توسط بایتا اس‌ام‌اس ناموفق بود.")
            raise SmsProviderAPIError(
                message,
                provider_code=str(data.get("code") or data.get("status") or ""),
                response_data=data,
            )

        body = data.get("data") if isinstance(data.get("data"), dict) else data
        message_id = str(
            body.get("id")
            or body.get("message_id")
            or body.get("messageId")
            or ""
        ).strip()
        if not message_id:
            raise SmsProviderAPIError(
                "پاسخ سرویس بایتا فاقد شناسه پیامک (id) است.",
                response_data=data,
            )

        raw_status = str(body.get("status") or "PENDING").strip().upper()
        if raw_status == "FAILED":
            return SmsSendResult(
                accepted=False,
                provider_message_id=message_id,
                status="failed",
                response_code=raw_status,
                message=str(body.get("errorMessage") or body.get("message") or "ارسال پیامک با خطا مواجه شد."),
                raw_response=data,
            )

        normalized_status = "sent" if raw_status == "SENT" else "queued"
        return SmsSendResult(
            accepted=True,
            provider_message_id=message_id,
            status=normalized_status,
            response_code=raw_status,
            message=str(body.get("message") or "پیامک با موفقیت در صف ارسال بایتا قرار گرفت."),
            raw_response=data,
        )

    def send_plain(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        url = self.build_endpoint_url(cleaned["base_url"], cleaned["send_endpoint"])
        headers = self._build_headers(cleaned)
        payload = self._build_plain_payload(context)
        _status, data = self._request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=False,
        )
        return self._parse_send_response(data)

    def send_pattern(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        endpoint = cleaned.get("pattern_endpoint") or cleaned["send_endpoint"]
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        payload = self._build_otp_payload(context)
        _status, data = self._request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=False,
        )
        return self._parse_send_response(data)

    def check_status(self, *, config: dict[str, Any], provider_message_id: str) -> SmsStatusResult:
        cleaned = self.validate_config(config, require_complete=True)
        raw_id = str(provider_message_id or "").strip()
        try:
            message_uuid = str(uuid.UUID(raw_id))
        except ValueError as exc:
            raise SmsValidationError("شناسه پیامک بایتا باید یک UUID معتبر باشد.") from exc

        endpoint = str(cleaned.get("status_endpoint") or "/api/sms-gateway/status/{id}").strip()
        if "{id}" in endpoint:
            resolved_endpoint = endpoint.replace("{id}", message_uuid)
        else:
            resolved_endpoint = f"{endpoint.rstrip('/')}/{message_uuid}"
        url = self.build_endpoint_url(cleaned["base_url"], resolved_endpoint)
        headers = self._build_headers(cleaned)
        _status, data = self._request(
            "GET",
            url,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=True,
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else data
        raw_status = str(body.get("status") or "UNKNOWN").strip().upper()
        if raw_status in {"PENDING", "PROCESSING"}:
            normalized_status = "queued"
        elif raw_status == "SENT":
            # Bytea SENT means dispatched by the connected device, not a recipient delivery receipt.
            normalized_status = "sent"
        elif raw_status == "FAILED":
            normalized_status = "failed"
        else:
            normalized_status = "unknown"

        error_message = str(body.get("errorMessage") or body.get("message") or "").strip()
        return SmsStatusResult(
            status=normalized_status,
            delivered=False,
            response_code=raw_status,
            message=error_message,
            raw_response=data,
        )

    def check_device_status(self, *, config: dict[str, Any]) -> SmsDeviceStatusResult:
        cleaned = self.validate_config(config, require_complete=True)
        endpoint = str(cleaned.get("device_status_endpoint") or "/api/sms-gateway/device-status").strip()
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        _status, data = self._request(
            "GET",
            url,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=True,
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else data
        return SmsDeviceStatusResult(
            online=bool(body.get("online", False)),
            connected_devices=int(body.get("connectedDevices") or 0),
            supports_multiple_devices=bool(body.get("supportsMultipleDevices", False)),
            project_id=str(body.get("projectId") or "").strip(),
            raw_response=data,
        )

    @staticmethod
    def _validate_snapshot_header(source_id: str, source_updated_at: datetime | str) -> tuple[str, str]:
        clean_source_id = str(source_id or "").strip()
        if not clean_source_id:
            raise SmsValidationError("شناسه فروشگاه (sourceId) الزامی است.")
        if len(clean_source_id) > MAX_SOURCE_ID_LENGTH:
            raise SmsValidationError(
                f"شناسه فروشگاه (sourceId) نمی‌تواند بیشتر از {MAX_SOURCE_ID_LENGTH} کاراکتر باشد."
            )
        try:
            normalized_updated_at = validate_iso8601_with_timezone(
                source_updated_at,
                field_name="sourceUpdatedAt",
            )
        except ValueError as exc:
            raise SmsValidationError(str(exc)) from exc
        return clean_source_id, normalized_updated_at

    @staticmethod
    def _serialize_customer_summary(item: CustomerPurchaseSummary | dict[str, Any]) -> dict[str, Any]:
        if isinstance(item, CustomerPurchaseSummary):
            raw_phone = item.phone
            first_name = item.first_name
            last_name = item.last_name
            completed_count = item.completed_count
            first_completed_at = item.first_completed_at
            last_completed_at = item.last_completed_at
            totals = item.totals
        elif isinstance(item, dict):
            raw_phone = item.get("phone", "")
            first_name = item.get("firstName") if "firstName" in item else item.get("first_name", "")
            last_name = item.get("lastName") if "lastName" in item else item.get("last_name", "")
            completed_count = (
                item.get("completedCount") if "completedCount" in item else item.get("completed_count")
            )
            first_completed_at = (
                item.get("firstCompletedAt")
                if "firstCompletedAt" in item
                else item.get("first_completed_at")
            )
            last_completed_at = (
                item.get("lastCompletedAt")
                if "lastCompletedAt" in item
                else item.get("last_completed_at")
            )
            totals = item.get("totals", {})
        else:
            raise SmsValidationError("ساختار خلاصه خرید مشتری نامعتبر است.")

        phone = ByteaSmsProvider._validate_recipient(str(raw_phone or ""))

        if isinstance(completed_count, bool) or not isinstance(completed_count, int) or completed_count < 0:
            raise SmsValidationError(
                f"مقدار completedCount برای شماره {phone} باید یک عدد صحیح نامنفی باشد."
            )

        serialized: dict[str, Any] = {
            "phone": phone,
            "completedCount": completed_count,
        }

        clean_first_name = str(first_name or "").strip()
        if clean_first_name:
            if len(clean_first_name) > MAX_CUSTOMER_NAME_LENGTH:
                raise SmsValidationError(
                    f"نام مشتری ({phone}) نمی‌تواند بیشتر از {MAX_CUSTOMER_NAME_LENGTH} کاراکتر باشد."
                )
            serialized["firstName"] = clean_first_name

        clean_last_name = str(last_name or "").strip()
        if clean_last_name:
            if len(clean_last_name) > MAX_CUSTOMER_NAME_LENGTH:
                raise SmsValidationError(
                    f"نام خانوادگی مشتری ({phone}) نمی‌تواند بیشتر از {MAX_CUSTOMER_NAME_LENGTH} کاراکتر باشد."
                )
            serialized["lastName"] = clean_last_name

        if completed_count == 0:
            if totals:
                raise SmsValidationError(
                    f"برای مشتری با صفر خرید تکمیل‌شده ({phone})، مجموع مبالغ (totals) باید خالی باشد."
                )
            serialized["totals"] = {}
            return serialized

        if first_completed_at is None or last_completed_at is None:
            raise SmsValidationError(
                f"برای مشتری با خرید تکمیل‌شده ({phone})، firstCompletedAt و lastCompletedAt الزامی است."
            )

        try:
            first_iso = validate_iso8601_with_timezone(first_completed_at, field_name="firstCompletedAt")
            last_iso = validate_iso8601_with_timezone(last_completed_at, field_name="lastCompletedAt")
        except ValueError as exc:
            raise SmsValidationError(f"{exc} ({phone})") from exc

        if datetime.fromisoformat(first_iso) > datetime.fromisoformat(last_iso):
            raise SmsValidationError(
                f"تاریخ اولین خرید نمی‌تواند از آخرین خرید جدیدتر باشد ({phone})."
            )

        if not isinstance(totals, dict) or not totals:
            raise SmsValidationError(
                f"برای مشتری با خرید تکمیل‌شده ({phone})، شیء totals الزامی و غیرخالی است."
            )

        serialized_totals: dict[str, str] = {}
        for currency, amount in totals.items():
            code = str(currency or "").strip()
            if not code:
                raise SmsValidationError(f"کد ارز در totals برای شماره {phone} نمی‌تواند خالی باشد.")
            if isinstance(amount, bool):
                raise SmsValidationError(f"مبلغ نامعتبر برای ارز {code} ({phone}).")
            try:
                dec = Decimal(str(amount).strip())
            except (InvalidOperation, ValueError) as exc:
                raise SmsValidationError(f"مبلغ اعشاری نامعتبر برای ارز {code} ({phone}).") from exc
            if not dec.is_finite():
                raise SmsValidationError(f"مبلغ نامعتبر برای ارز {code} ({phone}).")
            serialized_totals[code] = str(dec)

        serialized["firstCompletedAt"] = first_iso
        serialized["lastCompletedAt"] = last_iso
        serialized["totals"] = serialized_totals
        return serialized

    def import_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
    ) -> PurchaseSummaryImportResult:
        cleaned = self.validate_config(config, require_complete=True)
        clean_source_id, normalized_updated_at = self._validate_snapshot_header(
            source_id, source_updated_at
        )

        customer_list = list(customers)
        if not customer_list or len(customer_list) > MAX_CUSTOMERS_PER_BATCH:
            raise SmsValidationError(
                f"هر دسته ارسال خلاصه خرید باید شامل ۱ تا {MAX_CUSTOMERS_PER_BATCH} مشتری باشد."
            )

        serialized_customers: list[dict[str, Any]] = []
        seen_phones: set[str] = set()
        for item in customer_list:
            serialized = self._serialize_customer_summary(item)
            phone = serialized["phone"]
            if phone in seen_phones:
                raise SmsValidationError(f"شماره موبایل {phone} در این دسته تکراری است.")
            seen_phones.add(phone)
            serialized_customers.append(serialized)

        endpoint = str(
            cleaned.get("purchase_summaries_import_endpoint")
            or "/api/sms-gateway/customer-purchase-summaries/import"
        ).strip()
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        payload = {
            "sourceId": clean_source_id,
            "sourceUpdatedAt": normalized_updated_at,
            "customers": serialized_customers,
        }
        _status, data = self._request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=False,
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else data
        return PurchaseSummaryImportResult(
            accepted=int(body.get("accepted") or 0),
            skipped=int(body.get("skipped") or 0),
            raw_response=data,
        )

    def complete_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
    ) -> dict[str, Any]:
        cleaned = self.validate_config(config, require_complete=True)
        clean_source_id, normalized_updated_at = self._validate_snapshot_header(
            source_id, source_updated_at
        )
        endpoint = str(
            cleaned.get("purchase_summaries_complete_endpoint")
            or "/api/sms-gateway/customer-purchase-summaries/complete"
        ).strip()
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        payload = {
            "sourceId": clean_source_id,
            "sourceUpdatedAt": normalized_updated_at,
        }
        _status, data = self._request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
            retry_on_timeout=False,
        )
        return data

    def sync_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
        batch_size: int = MAX_CUSTOMERS_PER_BATCH,
    ) -> PurchaseSummarySnapshotResult:
        if batch_size < 1 or batch_size > MAX_CUSTOMERS_PER_BATCH:
            raise SmsValidationError(
                f"اندازه دسته باید بین ۱ تا {MAX_CUSTOMERS_PER_BATCH} باشد."
            )
        clean_source_id, normalized_updated_at = self._validate_snapshot_header(
            source_id, source_updated_at
        )
        customer_list = list(customers)
        if not customer_list:
            raise SmsValidationError("لیست مشتریان برای همگام‌سازی نمی‌تواند خالی باشد.")

        # Validate the entire snapshot upfront so partial batches are never sent for invalid data.
        serialized_all: list[dict[str, Any]] = []
        seen_phones: set[str] = set()
        for item in customer_list:
            serialized = self._serialize_customer_summary(item)
            phone = serialized["phone"]
            if phone in seen_phones:
                raise SmsValidationError(f"شماره موبایل {phone} در اسنپ‌شات تکراری است.")
            seen_phones.add(phone)
            serialized_all.append(serialized)

        total_accepted = 0
        total_skipped = 0
        batches_sent = 0
        raw_responses: list[dict[str, Any]] = []

        for idx in range(0, len(serialized_all), batch_size):
            batch = serialized_all[idx : idx + batch_size]
            batch_result = self.import_customer_purchase_summaries(
                config=config,
                source_id=clean_source_id,
                source_updated_at=normalized_updated_at,
                customers=batch,
            )
            batches_sent += 1
            total_accepted += batch_result.accepted
            total_skipped += batch_result.skipped
            raw_responses.append(batch_result.raw_response)

        complete_data = self.complete_customer_purchase_summaries(
            config=config,
            source_id=clean_source_id,
            source_updated_at=normalized_updated_at,
        )
        raw_responses.append(complete_data)
        return PurchaseSummarySnapshotResult(
            source_id=clean_source_id,
            source_updated_at=normalized_updated_at,
            total_customers=len(serialized_all),
            batches_sent=batches_sent,
            accepted=total_accepted,
            skipped=total_skipped,
            completed=True,
            raw_responses=raw_responses,
        )
