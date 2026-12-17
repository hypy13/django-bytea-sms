"""Base Strategy interface, declarative config fields, and HTTP transport helpers for SMS providers."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError

from ..conf import app_settings
from ..exceptions import (
    SmsConfigurationError,
    SmsProviderAPIError,
    SmsRetryableError,
)


@dataclass(frozen=True)
class ProviderField:
    """Declarative configuration field for schema-driven Admin forms and validation."""

    name: str
    label: str
    field_type: str = "text"  # "text" | "password" | "bool" | "int" | "textarea" | "choice" | "url"
    secret: bool = False
    required: bool = False
    default: Any = ""
    help_text: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    validator: Callable[[Any], Any] | None = None


@dataclass(frozen=True)
class SmsDispatchContext:
    """Normalized outbound SMS payload passed to a provider strategy."""

    recipient: str
    message: str = ""
    message_type: str = "plain"  # "plain" | "pattern"
    sender_line: str = ""
    pattern_code: str = ""
    tokens: dict[str, Any] = field(default_factory=dict)
    tracking_code: str = ""
    external_reference: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SmsSendResult:
    """Normalized result returned by an SMS provider after sending."""

    accepted: bool
    provider_message_id: str = ""
    status: str = "sent"  # "sent" | "queued" | "delivered" | "dry_run" | "failed"
    response_code: str = ""
    message: str = ""
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SmsStatusResult:
    """Normalized delivery status check result."""

    status: str  # "queued" | "sent" | "delivered" | "failed" | "unknown"
    delivered: bool = False
    response_code: str = ""
    message: str = ""
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SmsDeviceStatusResult:
    """Normalized connected device availability status from an SMS gateway."""

    online: bool
    connected_devices: int = 0
    supports_multiple_devices: bool = False
    project_id: str = ""
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CustomerPurchaseSummary:
    """Aggregated per-customer purchase summary for gateway customer categorization."""

    phone: str
    completed_count: int
    totals: dict[str, Any] = field(default_factory=dict)
    first_name: str = ""
    last_name: str = ""
    first_completed_at: datetime | str | None = None
    last_completed_at: datetime | str | None = None


@dataclass(frozen=True)
class PurchaseSummaryImportResult:
    """Result of importing a batch of customer purchase summaries."""

    accepted: int = 0
    skipped: int = 0
    raw_response: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PurchaseSummarySnapshotResult:
    """Aggregated result of importing and completing a full customer purchase snapshot."""

    source_id: str
    source_updated_at: str
    total_customers: int
    batches_sent: int
    accepted: int
    skipped: int
    completed: bool
    raw_responses: list[dict[str, Any]] = field(default_factory=list)


def default_http_request(
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    form_body: dict[str, Any] | None = None,
    query_params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    retry_on_timeout: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Perform an HTTP JSON/form request using Python stdlib urllib."""
    parsed = urlsplit(url)
    is_local_http = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}
    allow_http = bool(app_settings.ALLOW_INSECURE_HTTP_URLS) or is_local_http
    if parsed.scheme not in ({"https", "http"} if allow_http else {"https"}) or not parsed.hostname:
        raise SmsConfigurationError(f"Unsupported SMS provider URL: {url!r}")

    target_url = url
    if query_params:
        sep = "&" if parsed.query else "?"
        target_url = f"{url}{sep}{urlencode(query_params)}"

    req_headers: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": "django-iran-sms/0.1",
    }
    body: bytes | None = None
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    elif form_body is not None:
        req_headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
        body = urlencode(form_body).encode("utf-8")

    if headers:
        req_headers.update(headers)

    request = Request(target_url, data=body, headers=req_headers, method=method.upper())
    try:
        with urlopen(request, timeout=timeout) as response:
            raw_body = response.read()
            status_code = response.status
    except HTTPError as exc:
        raw_body = exc.read()
        data = _decode_json_dict(raw_body)
        if exc.code == 504 and not retry_on_timeout:
            raise SmsProviderAPIError(
                "مهلت پاسخ دروازه پیامک (504) به پایان رسید؛ برای جلوگیری از ارسال تکراری، درخواست تکرار نشد.",
                status_code=exc.code,
                response_data=data,
                retryable=False,
            ) from exc
        if exc.code == 429 or exc.code >= 500:
            raise SmsRetryableError(
                f"سرویس پیامک با خطای موقت {exc.code} پاسخ داد.",
                status_code=exc.code,
                response_data=data,
            ) from exc
        raise SmsProviderAPIError(
            f"سرویس پیامک با کد خطای {exc.code} پاسخ داد.",
            status_code=exc.code,
            response_data=data,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        is_timeout = (
            isinstance(exc, TimeoutError)
            or isinstance(getattr(exc, "reason", None), TimeoutError)
            or "timed out" in str(exc).lower()
        )
        if is_timeout and not retry_on_timeout:
            raise SmsProviderAPIError(
                "مهلت پاسخ سرویس‌دهنده پیامک به پایان رسید؛ برای جلوگیری از ارسال تکراری، درخواست تکرار نشد.",
                retryable=False,
            ) from exc
        raise SmsRetryableError("ارتباط با سرور سرویس‌دهنده پیامک برقرار نشد.") from exc

    data = _decode_json_dict(raw_body)
    if data is None:
        raise SmsProviderAPIError(
            "پاسخ دریافتی از سرویس‌دهنده پیامک قالب JSON معتبر ندارد.",
            status_code=status_code,
        )
    return status_code, data


def _decode_json_dict(raw_body: bytes) -> dict[str, Any] | None:
    if not raw_body:
        return {}
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(decoded, dict):
        return decoded
    return {"data": decoded}


class BaseSmsProvider(ABC):
    """Strategy interface implemented by every SMS provider plugin."""

    code: str = ""
    name: str = ""
    default_title: str = ""
    description: str = ""
    supports_plain: bool = True
    supports_pattern: bool = False
    supports_status_check: bool = False
    supports_device_status: bool = False
    supports_customer_purchase_summaries: bool = False
    default_active: bool = False
    default_sort_order: int = 10
    config_schema: tuple[ProviderField, ...] = ()

    def __init__(self, http_request: Callable[..., tuple[int, dict[str, Any]]] | None = None) -> None:
        self._http_request = http_request or default_http_request

    @classmethod
    def secret_field_names(cls) -> frozenset[str]:
        return frozenset(field.name for field in cls.config_schema if field.secret)

    @classmethod
    def public_field_names(cls) -> frozenset[str]:
        return frozenset(field.name for field in cls.config_schema if not field.secret)

    def split_config(self, merged_config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Split a merged configuration dict into (public_settings, encrypted_credentials)."""
        public: dict[str, Any] = {}
        secrets: dict[str, Any] = {}
        secret_names = self.secret_field_names()
        for field_def in self.config_schema:
            if field_def.name not in merged_config:
                continue
            value = merged_config[field_def.name]
            if field_def.name in secret_names:
                secrets[field_def.name] = value
            else:
                public[field_def.name] = value
        return public, secrets

    def validate_config(self, config: dict[str, Any], *, require_complete: bool = False) -> dict[str, Any]:
        """Validate and normalize provider-specific settings and credentials."""
        cleaned: dict[str, Any] = {}
        errors: dict[str, list[str]] = {}

        for field_def in self.config_schema:
            raw_value = config.get(field_def.name, field_def.default)
            if field_def.field_type == "bool":
                value: Any = bool(raw_value)
            elif field_def.field_type == "int":
                if raw_value in ("", None):
                    value = field_def.default if field_def.default != "" else None
                else:
                    try:
                        value = int(raw_value)
                    except (TypeError, ValueError):
                        errors.setdefault(field_def.name, []).append("لطفاً یک عدد صحیح وارد کنید.")
                        continue
            else:
                value = "" if raw_value is None else str(raw_value).strip()

            is_missing = value in ("", None)
            if require_complete and field_def.required and is_missing:
                errors.setdefault(field_def.name, []).append(
                    f"فیلد «{field_def.label}» برای فعال‌سازی الزامی است."
                )
                continue

            if not is_missing and field_def.validator is not None:
                try:
                    value = field_def.validator(value)
                except ValueError as exc:
                    errors.setdefault(field_def.name, []).append(str(exc))
                    continue

            cleaned[field_def.name] = value

        if errors:
            raise ValidationError(errors)
        return cleaned

    def is_configured(self, config: dict[str, Any]) -> bool:
        """Return True when all required provider fields are validly populated."""
        if config.get("dry_run"):
            try:
                self.validate_config(config, require_complete=False)
                return True
            except ValidationError:
                return False
        try:
            self.validate_config(config, require_complete=True)
            return True
        except ValidationError:
            return False

    def timeout_seconds(self, config: dict[str, Any]) -> int:
        raw = config.get("timeout_seconds") or app_settings.HTTP_TIMEOUT_SECONDS
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return 15

    @staticmethod
    def build_endpoint_url(base_url: str, endpoint_or_path: str) -> str:
        """Resolve a full endpoint URL from Admin-configured base_url and path/URL."""
        endpoint = str(endpoint_or_path or "").strip()
        if "://" in endpoint:
            return endpoint
        base = str(base_url or "").strip().rstrip("/")
        if not endpoint:
            return base
        if not endpoint.startswith("/"):
            endpoint = f"/{endpoint}"
        return f"{base}{endpoint}"

    def send(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        """Strategy entry point handling dry-run mode and plain vs pattern dispatch."""
        if config.get("dry_run"):
            return SmsSendResult(
                accepted=True,
                provider_message_id=f"DRY-{context.tracking_code or 'SMS'}",
                status="dry_run",
                response_code="dry_run",
                message="ارسال آزمایشی (Dry Run) بدون تماس با سرور انجام شد.",
                raw_response={
                    "dry_run": True,
                    "provider": self.code,
                    "recipient": context.recipient,
                    "message_type": context.message_type,
                },
            )

        if context.message_type == "pattern":
            if not self.supports_pattern:
                raise SmsConfigurationError(f"سرویس {self.code} از ارسال الگودار پشتیبانی نمی‌کند.")
            return self.send_pattern(config=config, context=context)

        if not self.supports_plain:
            raise SmsConfigurationError(f"سرویس {self.code} از ارسال متن ساده پشتیبانی نمی‌کند.")
        return self.send_plain(config=config, context=context)

    @abstractmethod
    def send_plain(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        """Send a plain text SMS via the provider API."""

    def send_pattern(self, *, config: dict[str, Any], context: SmsDispatchContext) -> SmsSendResult:
        """Send a template/pattern/lookup SMS (e.g., OTP) via the provider API."""
        raise NotImplementedError(f"Provider {self.code!r} does not implement pattern SMS sending.")

    def check_status(self, *, config: dict[str, Any], provider_message_id: str) -> SmsStatusResult:
        """Query delivery status for an already-sent provider message ID."""
        raise NotImplementedError(f"Provider {self.code!r} does not support delivery status checks.")

    def check_device_status(self, *, config: dict[str, Any]) -> SmsDeviceStatusResult:
        """Query connected device online availability for the provider account."""
        raise NotImplementedError(f"Provider {self.code!r} does not support device status checks.")

    def import_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
    ) -> PurchaseSummaryImportResult:
        """Import a batch of aggregated customer purchase summaries."""
        raise NotImplementedError(
            f"Provider {self.code!r} does not support customer purchase summary imports."
        )

    def complete_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
    ) -> dict[str, Any]:
        """Finalize a full customer purchase summary snapshot."""
        raise NotImplementedError(
            f"Provider {self.code!r} does not support customer purchase summary completion."
        )

    def sync_customer_purchase_summaries(
        self,
        *,
        config: dict[str, Any],
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
        batch_size: int = 100,
    ) -> PurchaseSummarySnapshotResult:
        """Batch-import and complete a full customer purchase summary snapshot."""
        raise NotImplementedError(
            f"Provider {self.code!r} does not support customer purchase summary sync."
        )
