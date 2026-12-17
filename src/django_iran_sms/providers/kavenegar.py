"""Kavenegar (کاوه‌نگار) SMS provider strategy.

All endpoints, API key, and sender line settings are configured in Django Admin.
Request/response payload mappers are isolated so exact parameters can be
adjusted against your Kavenegar documentation without touching core models or services.
"""

from __future__ import annotations

from typing import Any

from ..exceptions import SmsProviderAPIError
from .base import (
    BaseSmsProvider,
    ProviderField,
    SmsDispatchContext,
    SmsSendResult,
    SmsStatusResult,
)
from .validators import validate_base_url, validate_endpoint_or_url


class KavenegarProvider(BaseSmsProvider):
    """Kavenegar SMS provider strategy with Admin-configurable endpoints and encrypted API key."""

    code = "kavenegar"
    name = "Kavenegar"
    default_title = "کاوه‌نگار (Kavenegar)"
    description = "ارسال پیامک و اعتبارسنجی (Lookup/OTP) از طریق وب‌سرویس کاوه‌نگار"
    supports_plain = True
    supports_pattern = True
    supports_status_check = True
    default_active = False
    default_sort_order = 2
    config_schema = (
        ProviderField(
            name="api_key",
            label="کلید API کاوه‌نگار",
            field_type="password",
            secret=True,
            required=True,
            help_text="کلید API دریافتی از پنل کاوه‌نگار (به‌صورت رمزنگاری‌شده ذخیره می‌شود).",
        ),
        ProviderField(
            name="base_url",
            label="نشانی پایه API (Base URL)",
            field_type="url",
            secret=False,
            required=True,
            default="https://api.kavenegar.com/v1",
            validator=validate_base_url,
            help_text="نشانی پایه وب‌سرویس کاوه‌نگار (پیش‌فرض: https://api.kavenegar.com/v1).",
        ),
        ProviderField(
            name="send_endpoint",
            label="مسیر ارسال پیامک ساده",
            field_type="text",
            secret=False,
            required=True,
            default="/{api_key}/sms/send.json",
            validator=validate_endpoint_or_url,
            help_text="مسیر ارسال ساده. از {api_key} برای جایگذاری خودکار کلید API استفاده کنید.",
        ),
        ProviderField(
            name="lookup_endpoint",
            label="مسیر ارسال اعتبارسنجی (Lookup/OTP)",
            field_type="text",
            secret=False,
            required=False,
            default="/{api_key}/verify/lookup.json",
            validator=validate_endpoint_or_url,
            help_text="مسیر ارسال پیامک با الگوی تاییدشده کاوه‌نگار (verify/lookup.json).",
        ),
        ProviderField(
            name="status_endpoint",
            label="مسیر استعلام وضعیت پیامک",
            field_type="text",
            secret=False,
            required=False,
            default="/{api_key}/sms/status.json",
            validator=validate_endpoint_or_url,
            help_text="مسیر استعلام وضعیت تحویل پیامک (sms/status.json).",
        ),
        ProviderField(
            name="sender_number",
            label="شماره خط ارسال‌کننده",
            field_type="text",
            secret=False,
            required=False,
            default="",
            help_text="شماره خط اختصاصی کاوه‌نگار (اختیاری برای Lookup).",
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

    def _resolve_endpoint(self, cleaned: dict[str, Any], endpoint_key: str) -> str:
        template = str(cleaned.get(endpoint_key) or "").strip()
        resolved = template.replace("{api_key}", str(cleaned.get("api_key") or "").strip())
        return self.build_endpoint_url(cleaned["base_url"], resolved)

    @staticmethod
    def _build_plain_form(cleaned: dict[str, Any], context: SmsDispatchContext) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "receptor": context.recipient,
            "message": context.message,
        }
        sender = context.sender_line or str(cleaned.get("sender_number") or "").strip()
        if sender:
            payload["sender"] = sender
        return payload

    @staticmethod
    def _build_lookup_form(context: SmsDispatchContext) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "receptor": context.recipient,
            "template": context.pattern_code,
        }
        tokens = dict(context.tokens or {})
        if "token" in tokens:
            for key in ("token", "token2", "token3", "token10", "token20", "type"):
                if key in tokens and tokens[key] not in (None, ""):
                    payload[key] = str(tokens[key])
        else:
            values = [str(v) for v in tokens.values() if v not in (None, "")]
            if len(values) >= 1:
                payload["token"] = values[0]
            if len(values) >= 2:
                payload["token2"] = values[1]
            if len(values) >= 3:
                payload["token3"] = values[2]
        return payload

    @staticmethod
    def _parse_response(data: dict[str, Any]) -> SmsSendResult:
        meta = data.get("return") if isinstance(data.get("return"), dict) else {}
        return_status = meta.get("status")
        if return_status is not None and int(return_status) != 200:
            raise SmsProviderAPIError(
                str(meta.get("message") or "ارسال پیامک توسط کاوه‌نگار ناموفق بود."),
                provider_code=str(return_status),
                response_data=data,
            )

        entries = data.get("entries")
        first_entry = entries[0] if isinstance(entries, list) and entries and isinstance(entries[0], dict) else {}
        message_id = str(first_entry.get("messageid") or "").strip()
        return SmsSendResult(
            accepted=True,
            provider_message_id=message_id,
            status="sent",
            response_code=str(return_status or 200),
            message=str(meta.get("message") or "پیامک با موفقیت توسط کاوه‌نگار ثبت شد."),
            raw_response=data,
        )

    def send_plain(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        url = self._resolve_endpoint(cleaned, "send_endpoint")
        form_body = self._build_plain_form(cleaned, context)
        _status, data = self._http_request(
            "POST",
            url,
            form_body=form_body,
            timeout=self.timeout_seconds(cleaned),
        )
        return self._parse_response(data)

    def send_pattern(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        url = self._resolve_endpoint(cleaned, "lookup_endpoint")
        form_body = self._build_lookup_form(context)
        _status, data = self._http_request(
            "POST",
            url,
            form_body=form_body,
            timeout=self.timeout_seconds(cleaned),
        )
        return self._parse_response(data)

    def check_status(self, *, config: dict[str, Any], provider_message_id: str) -> SmsStatusResult:
        cleaned = self.validate_config(config, require_complete=True)
        if not cleaned.get("status_endpoint"):
            raise SmsProviderAPIError("مسیر استعلام وضعیت برای کاوه‌نگار تنظیم نشده است.")
        url = self._resolve_endpoint(cleaned, "status_endpoint")
        _status, data = self._http_request(
            "POST",
            url,
            form_body={"messageid": provider_message_id},
            timeout=self.timeout_seconds(cleaned),
        )
        meta = data.get("return") if isinstance(data.get("return"), dict) else {}
        entries = data.get("entries")
        first_entry = entries[0] if isinstance(entries, list) and entries and isinstance(entries[0], dict) else {}
        status_code = first_entry.get("status")
        delivered = status_code == 10
        failed = status_code in {6, 11, 13, 14, 100}
        normalized = "delivered" if delivered else ("failed" if failed else "sent")
        return SmsStatusResult(
            status=normalized,
            delivered=delivered,
            response_code=str(status_code or meta.get("status") or ""),
            message=str(first_entry.get("statustext") or meta.get("message") or ""),
            raw_response=data,
        )
