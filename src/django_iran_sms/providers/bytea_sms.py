"""Bytea SMS (https://club.bytea.ir/) provider strategy.

All endpoints, authentication headers, tokens, and sender settings are
configured in Django Admin. Request/response payload mappers are isolated
in helper methods so exact API schemas can be finalized against official docs.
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


class ByteaSmsProvider(BaseSmsProvider):
    """Bytea SMS provider strategy with Admin-configurable endpoints and encrypted API key."""

    code = "bytea_sms"
    name = "Bytea SMS"
    default_title = "بایتا اس‌ام‌اس (Bytea SMS)"
    description = "ارسال پیامک و کد تایید از طریق وب‌سرویس بایتا اس‌ام‌اس (club.bytea.ir)"
    supports_plain = True
    supports_pattern = True
    supports_status_check = True
    default_active = False
    default_sort_order = 1
    config_schema = (
        ProviderField(
            name="api_key",
            label="توکن / کلید API",
            field_type="password",
            secret=True,
            required=True,
            help_text="کلید یا توکن دریافتی از پنل بایتا اس‌ام‌اس (به‌صورت رمزنگاری‌شده ذخیره می‌شود).",
        ),
        ProviderField(
            name="base_url",
            label="نشانی پایه سرویس (Base URL)",
            field_type="url",
            secret=False,
            required=True,
            default="https://club.bytea.ir",
            validator=validate_base_url,
            help_text="نشانی پایه وب‌سرویس بایتا اس‌ام‌اس (مثلاً https://club.bytea.ir).",
        ),
        ProviderField(
            name="send_endpoint",
            label="مسیر ارسال پیامک ساده",
            field_type="text",
            secret=False,
            required=True,
            default="/api/v1/sms/send",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی (مانند /api/v1/sms/send) یا نشانی کامل HTTPS برای ارسال پیامک متنی.",
        ),
        ProviderField(
            name="pattern_endpoint",
            label="مسیر ارسال پیامک الگودار (Pattern/OTP)",
            field_type="text",
            secret=False,
            required=False,
            default="/api/v1/sms/pattern",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای ارسال پیامک با الگو / کد تایید.",
        ),
        ProviderField(
            name="status_endpoint",
            label="مسیر استعلام وضعیت پیامک",
            field_type="text",
            secret=False,
            required=False,
            default="/api/v1/sms/status",
            validator=validate_endpoint_or_url,
            help_text="مسیر نسبی یا نشانی کامل HTTPS برای بررسی وضعیت تحویل پیامک.",
        ),
        ProviderField(
            name="auth_header",
            label="نام هدر احراز هویت",
            field_type="text",
            secret=False,
            required=False,
            default="Authorization",
            help_text="نام هدر HTTP برای ارسال کلید API (مثلاً Authorization یا X-API-Key).",
        ),
        ProviderField(
            name="auth_prefix",
            label="پیشوند توکن هدر",
            field_type="text",
            secret=False,
            required=False,
            default="Bearer",
            help_text="پیشوند مقدار هدر (مانند Bearer). در صورت عدم نیاز خالی بگذارید.",
        ),
        ProviderField(
            name="sender_number",
            label="شماره خط ارسال‌کننده",
            field_type="text",
            secret=False,
            required=False,
            default="",
            help_text="شماره خط اختصاصی یا اشتراکی برای ارسال پیامک.",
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
    def _build_headers(cleaned: dict[str, Any]) -> dict[str, str]:
        header_name = str(cleaned.get("auth_header") or "Authorization").strip()
        prefix = str(cleaned.get("auth_prefix") or "").strip()
        api_key = str(cleaned.get("api_key") or "").strip()
        header_value = f"{prefix} {api_key}".strip() if prefix else api_key
        return {header_name: header_value} if header_name and header_value else {}

    @staticmethod
    def _build_plain_payload(cleaned: dict[str, Any], context: SmsDispatchContext) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "recipient": context.recipient,
            "message": context.message,
        }
        sender = context.sender_line or str(cleaned.get("sender_number") or "").strip()
        if sender:
            payload["sender"] = sender
        if context.tracking_code:
            payload["reference"] = context.tracking_code
        return payload

    @staticmethod
    def _build_pattern_payload(cleaned: dict[str, Any], context: SmsDispatchContext) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "recipient": context.recipient,
            "pattern": context.pattern_code,
            "tokens": dict(context.tokens or {}),
        }
        sender = context.sender_line or str(cleaned.get("sender_number") or "").strip()
        if sender:
            payload["sender"] = sender
        if context.tracking_code:
            payload["reference"] = context.tracking_code
        return payload

    @staticmethod
    def _parse_send_response(data: dict[str, Any]) -> SmsSendResult:
        success_flag = data.get("success")
        if success_flag is False:
            message = str(data.get("message") or data.get("error") or "ارسال پیامک توسط بایتا اس‌ام‌اس ناموفق بود.")
            raise SmsProviderAPIError(
                message,
                provider_code=str(data.get("code") or data.get("status") or ""),
                response_data=data,
            )

        body = data.get("data") if isinstance(data.get("data"), dict) else data
        message_id = str(
            body.get("message_id")
            or body.get("messageId")
            or body.get("id")
            or body.get("tracking_code")
            or ""
        ).strip()
        return SmsSendResult(
            accepted=True,
            provider_message_id=message_id,
            status="sent",
            response_code=str(data.get("code") or data.get("status") or "ok"),
            message=str(data.get("message") or "پیامک با موفقیت به بایتا اس‌ام‌اس تحویل شد."),
            raw_response=data,
        )

    def send_plain(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        url = self.build_endpoint_url(cleaned["base_url"], cleaned["send_endpoint"])
        headers = self._build_headers(cleaned)
        payload = self._build_plain_payload(cleaned, context)
        _status, data = self._http_request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
        )
        return self._parse_send_response(data)

    def send_pattern(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        cleaned = self.validate_config(config, require_complete=True)
        endpoint = cleaned.get("pattern_endpoint") or cleaned["send_endpoint"]
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        payload = self._build_pattern_payload(cleaned, context)
        _status, data = self._http_request(
            "POST",
            url,
            json_body=payload,
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
        )
        return self._parse_send_response(data)

    def check_status(self, *, config: dict[str, Any], provider_message_id: str) -> SmsStatusResult:
        cleaned = self.validate_config(config, require_complete=True)
        endpoint = cleaned.get("status_endpoint")
        if not endpoint:
            raise SmsProviderAPIError("مسیر استعلام وضعیت برای بایتا اس‌ام‌اس تنظیم نشده است.")
        url = self.build_endpoint_url(cleaned["base_url"], endpoint)
        headers = self._build_headers(cleaned)
        _status, data = self._http_request(
            "GET",
            url,
            query_params={"message_id": provider_message_id},
            headers=headers,
            timeout=self.timeout_seconds(cleaned),
        )
        body = data.get("data") if isinstance(data.get("data"), dict) else data
        raw_status = str(body.get("status") or "unknown").strip().lower()
        delivered = raw_status in {"delivered", "success", "10"}
        normalized_status = "delivered" if delivered else ("failed" if raw_status in {"failed", "undelivered"} else "sent")
        return SmsStatusResult(
            status=normalized_status,
            delivered=delivered,
            response_code=raw_status,
            message=str(data.get("message") or ""),
            raw_response=data,
        )
