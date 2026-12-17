"""Transactional SMS orchestration service, async dispatcher hook, and audit logger."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db import transaction as db_transaction
from django.utils import timezone

from .conf import app_settings
from .crypto import mask_secret, sanitize_payload
from .exceptions import (
    SmsConfigurationError,
    SmsProviderAPIError,
    SmsRetryableError,
    SmsStateError,
    SmsValidationError,
)
from .models import SmsMessage, SmsMessageEvent, SmsProviderConfig
from .providers.base import (
    CustomerPurchaseSummary,
    PurchaseSummaryImportResult,
    PurchaseSummarySnapshotResult,
    SmsDeviceStatusResult,
    SmsDispatchContext,
)
from .providers.validators import validate_iran_mobile, validate_otp_code
from .signals import sms_delivered, sms_failed, sms_queued, sms_sent


def _record_event(
    sms_message: SmsMessage,
    event_type: str,
    *,
    previous_status: str = "",
    new_status: str = "",
    actor: Any = None,
    message: str = "",
    payload: Any = None,
) -> SmsMessageEvent:
    return SmsMessageEvent.objects.create(
        sms_message=sms_message,
        event_type=event_type,
        previous_status=previous_status,
        new_status=new_status or sms_message.status,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        message=str(message or "")[:500],
        payload=sanitize_payload(payload) if payload else {},
    )


def _stored_body_and_tokens(
    *,
    body: str,
    tokens: dict[str, Any],
    is_sensitive: bool,
) -> tuple[str, dict[str, Any]]:
    if not is_sensitive or not app_settings.MASK_SENSITIVE_BODY_IN_LOGS:
        return body, dict(tokens)
    masked_body = "••••••" if body else ""
    masked_tokens = {k: mask_secret(str(v), visible_tail=0) for k, v in tokens.items()}
    return masked_body, masked_tokens


class SmsService:
    """High-level facade coordinating SMS provider strategies, persistence, retries, and signals."""

    @staticmethod
    def get_active_providers() -> list[SmsProviderConfig]:
        return SmsProviderConfig.objects.usable()

    @staticmethod
    def resolve_provider(slug: str | None = None) -> SmsProviderConfig:
        if slug:
            config_obj = SmsProviderConfig.objects.filter(slug=slug).first()
            if config_obj is None:
                raise SmsConfigurationError(f"سرویس‌دهنده پیامک با شناسه «{slug}» یافت نشد.")
            if not config_obj.is_usable():
                raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{config_obj.title}» فعال یا پیکربندی نشده است.")
            return config_obj

        default_cfg = SmsProviderConfig.objects.active().filter(is_default=True).first()
        if default_cfg is not None and default_cfg.is_usable():
            return default_cfg

        usable = SmsProviderConfig.objects.usable()
        if usable:
            return usable[0]
        raise SmsConfigurationError("هیچ سرویس‌دهنده پیامک فعال و پیکربندی‌شده‌ای در سیستم یافت نشد.")

    @classmethod
    def send_sms(
        cls,
        recipient: str,
        message: str,
        *,
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
        sender_line: str = "",
        related_object: Any = None,
        external_reference: str = "",
        owner: Any = None,
        metadata: dict[str, Any] | None = None,
        is_sensitive: bool = False,
        async_dispatch: bool = False,
        actor: Any = None,
    ) -> SmsMessage:
        text = str(message or "").strip()
        if not text:
            raise SmsValidationError("متن پیامک نمی‌تواند خالی باشد.")
        return cls._create_and_dispatch(
            message_type=SmsMessage.MessageType.PLAIN,
            recipient=recipient,
            body=text,
            pattern_code="",
            tokens={},
            provider_slug=provider_slug,
            provider_config=provider_config,
            sender_line=sender_line,
            related_object=related_object,
            external_reference=external_reference,
            owner=owner,
            metadata=metadata,
            is_sensitive=is_sensitive,
            async_dispatch=async_dispatch,
            actor=actor,
        )

    @classmethod
    def send_pattern(
        cls,
        recipient: str,
        pattern_code: str,
        tokens: dict[str, Any] | None = None,
        *,
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
        sender_line: str = "",
        related_object: Any = None,
        external_reference: str = "",
        owner: Any = None,
        metadata: dict[str, Any] | None = None,
        is_sensitive: bool = False,
        async_dispatch: bool = False,
        actor: Any = None,
    ) -> SmsMessage:
        pattern = str(pattern_code or "").strip()
        if not pattern:
            raise SmsValidationError("کد یا نام الگو (pattern_code) الزامی است.")
        return cls._create_and_dispatch(
            message_type=SmsMessage.MessageType.PATTERN,
            recipient=recipient,
            body="",
            pattern_code=pattern,
            tokens=dict(tokens or {}),
            provider_slug=provider_slug,
            provider_config=provider_config,
            sender_line=sender_line,
            related_object=related_object,
            external_reference=external_reference,
            owner=owner,
            metadata=metadata,
            is_sensitive=is_sensitive,
            async_dispatch=async_dispatch,
            actor=actor,
        )

    @classmethod
    def send_otp(
        cls,
        recipient: str,
        otp_code: str,
        *,
        pattern_code: str = "otp",
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
        sender_line: str = "",
        related_object: Any = None,
        external_reference: str = "",
        owner: Any = None,
        metadata: dict[str, Any] | None = None,
        is_sensitive: bool = True,
        async_dispatch: bool = False,
        actor: Any = None,
    ) -> SmsMessage:
        """Validate and dispatch a transactional 4-to-6-digit OTP code."""
        try:
            normalized_code = validate_otp_code(otp_code)
        except ValueError as exc:
            raise SmsValidationError(str(exc)) from exc
        return cls.send_pattern(
            recipient=recipient,
            pattern_code=pattern_code or "otp",
            tokens={"code": normalized_code},
            provider_slug=provider_slug,
            provider_config=provider_config,
            sender_line=sender_line,
            related_object=related_object,
            external_reference=external_reference,
            owner=owner,
            metadata=metadata,
            is_sensitive=is_sensitive,
            async_dispatch=async_dispatch,
            actor=actor,
        )

    @classmethod
    def _create_and_dispatch(
        cls,
        *,
        message_type: str,
        recipient: str,
        body: str,
        pattern_code: str,
        tokens: dict[str, Any],
        provider_slug: str | None,
        provider_config: SmsProviderConfig | None,
        sender_line: str,
        related_object: Any,
        external_reference: str,
        owner: Any,
        metadata: dict[str, Any] | None,
        is_sensitive: bool,
        async_dispatch: bool,
        actor: Any,
    ) -> SmsMessage:
        try:
            normalized_recipient = validate_iran_mobile(recipient)
        except ValueError as exc:
            raise SmsValidationError(str(exc)) from exc

        cfg = provider_config or cls.resolve_provider(provider_slug)
        if not cfg.is_usable():
            raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{cfg.title}» فعال یا پیکربندی نشده است.")

        provider = cfg.get_provider()
        if provider is None:
            raise SmsConfigurationError(f"کلاس استراتژی برای «{cfg.provider}» یافت نشد.")
        if message_type == SmsMessage.MessageType.PATTERN and not provider.supports_pattern:
            raise SmsConfigurationError(f"سرویس «{cfg.title}» از پیامک الگودار پشتیبانی نمی‌کند.")
        if message_type == SmsMessage.MessageType.PLAIN and not provider.supports_plain:
            raise SmsConfigurationError(f"سرویس «{cfg.title}» از پیامک متنی ساده پشتیبانی نمی‌کند.")

        content_type = None
        object_id = ""
        if related_object is not None:
            content_type = ContentType.objects.get_for_model(related_object, for_concrete_model=False)
            object_id = str(related_object.pk)

        stored_body, stored_tokens = _stored_body_and_tokens(
            body=body,
            tokens=tokens,
            is_sensitive=is_sensitive,
        )
        resolved_sender = str(sender_line or cfg.get_config().get("sender_number") or "").strip()

        with db_transaction.atomic():
            sms_msg = SmsMessage.objects.create(
                provider_config=cfg,
                provider_code=cfg.provider,
                message_type=message_type,
                recipient=normalized_recipient,
                sender_line=resolved_sender,
                body=stored_body,
                pattern_code=pattern_code,
                template_tokens=stored_tokens,
                is_sensitive=is_sensitive,
                status=SmsMessage.Status.QUEUED if async_dispatch else SmsMessage.Status.CREATED,
                content_type=content_type,
                object_id=object_id,
                external_reference=str(external_reference or ""),
                owner=owner if getattr(owner, "is_authenticated", False) else None,
                metadata=sanitize_payload(metadata or {}),
            )
            _record_event(
                sms_msg,
                SmsMessageEvent.EventType.CREATED,
                new_status=sms_msg.status,
                actor=actor or owner,
                message=f"ثبت پیامک برای ارسال با {cfg.title}",
            )

            if async_dispatch:
                dispatcher = app_settings.ASYNC_DISPATCHER
                if dispatcher is None:
                    raise SmsConfigurationError(
                        "ارسال غیرهم‌زمان فعال شده ولی IRAN_SMS['ASYNC_DISPATCHER'] تنظیم نشده است."
                    )
                _record_event(
                    sms_msg,
                    SmsMessageEvent.EventType.QUEUED,
                    previous_status=SmsMessage.Status.CREATED,
                    new_status=SmsMessage.Status.QUEUED,
                    actor=actor or owner,
                    message="پیامک در صف ارسال غیرهم‌زمان قرار گرفت.",
                )
                # Pass plaintext runtime payload only in memory to the dispatcher if needed,
                # or dispatch by ID when non-sensitive.
                sms_queued.send(sender=cls, sms_message=sms_msg)
                if is_sensitive and app_settings.MASK_SENSITIVE_BODY_IN_LOGS:
                    runtime_payload = {"body": body, "tokens": tokens}
                    db_transaction.on_commit(lambda: dispatcher(str(sms_msg.id), runtime_payload=runtime_payload))
                else:
                    db_transaction.on_commit(lambda: dispatcher(str(sms_msg.id)))
                return sms_msg

        return cls.dispatch_message(
            sms_msg.id,
            runtime_body=body,
            runtime_tokens=tokens,
            actor=actor,
        )

    @classmethod
    def dispatch_message(
        cls,
        message_id: uuid.UUID | str,
        *,
        runtime_body: str | None = None,
        runtime_tokens: dict[str, Any] | None = None,
        raise_retryable: bool = False,
        actor: Any = None,
    ) -> SmsMessage:
        """Execute provider HTTP dispatch for a persisted SmsMessage."""
        with db_transaction.atomic():
            sms_msg = (
                SmsMessage.objects.select_for_update()
                .select_related("provider_config")
                .filter(pk=message_id)
                .first()
            )
            if sms_msg is None:
                raise SmsStateError(f"پیامک با شناسه {message_id} یافت نشد.")
            if sms_msg.status in (SmsMessage.Status.SENT, SmsMessage.Status.DELIVERED, SmsMessage.Status.DRY_RUN):
                return sms_msg

            cfg = sms_msg.provider_config
            provider = cfg.get_provider()
            if provider is None or not cfg.is_usable():
                prev = sms_msg.status
                sms_msg.status = SmsMessage.Status.FAILED
                sms_msg.failure_reason = "سرویس‌دهنده پیامک غیرفعال یا فاقد پیکربندی معتبر است."
                sms_msg.save(update_fields=("status", "failure_reason", "updated_at"))
                _record_event(
                    sms_msg,
                    SmsMessageEvent.EventType.FAILED,
                    previous_status=prev,
                    new_status=sms_msg.status,
                    actor=actor,
                    message=sms_msg.failure_reason,
                )
                sms_failed.send(sender=cls, sms_message=sms_msg, reason=sms_msg.failure_reason)
                return sms_msg

            provider_config_dict = cfg.get_config()
            context = SmsDispatchContext(
                recipient=sms_msg.recipient,
                message=runtime_body if runtime_body is not None else sms_msg.body,
                message_type=sms_msg.message_type,
                sender_line=sms_msg.sender_line,
                pattern_code=sms_msg.pattern_code,
                tokens=runtime_tokens if runtime_tokens is not None else (sms_msg.template_tokens or {}),
                tracking_code=sms_msg.tracking_code,
                external_reference=sms_msg.external_reference,
                metadata=sms_msg.metadata or {},
            )

            prev_status = sms_msg.status
            sms_msg.attempts_count += 1
            sms_msg.save(update_fields=("attempts_count", "updated_at"))
            _record_event(
                sms_msg,
                SmsMessageEvent.EventType.DISPATCHED,
                previous_status=prev_status,
                new_status=prev_status,
                actor=actor,
                message=f"شروع تلاش شماره {sms_msg.attempts_count} با {cfg.title}",
            )

        retry_exc: SmsRetryableError | None = None
        api_exc: SmsProviderAPIError | None = None
        result = None
        try:
            result = provider.send(config=provider_config_dict, context=context)
        except SmsRetryableError as exc:
            retry_exc = exc
        except SmsProviderAPIError as exc:
            api_exc = exc

        with db_transaction.atomic():
            locked = SmsMessage.objects.select_for_update().get(pk=sms_msg.pk)
            if retry_exc is not None:
                locked.response_code = str(retry_exc.provider_code or retry_exc.status_code or "")
                locked.failure_reason = str(retry_exc)[:500]
                if raise_retryable:
                    locked.save(update_fields=("response_code", "failure_reason", "updated_at"))
                    _record_event(
                        locked,
                        SmsMessageEvent.EventType.RETRIED,
                        previous_status=prev_status,
                        new_status=locked.status,
                        actor=actor,
                        message=f"خطای موقت؛ در انتظار تلاش مجدد: {retry_exc}",
                        payload=retry_exc.response_data,
                    )
                else:
                    locked.status = SmsMessage.Status.FAILED
                    locked.save(update_fields=("status", "response_code", "failure_reason", "updated_at"))
                    _record_event(
                        locked,
                        SmsMessageEvent.EventType.FAILED,
                        previous_status=prev_status,
                        new_status=locked.status,
                        actor=actor,
                        message=locked.failure_reason,
                        payload=retry_exc.response_data,
                    )
                    sms_failed.send(sender=cls, sms_message=locked, reason=locked.failure_reason)
            elif api_exc is not None:
                locked.status = SmsMessage.Status.FAILED
                locked.response_code = str(api_exc.provider_code or api_exc.status_code or "")
                locked.failure_reason = str(api_exc)[:500]
                locked.save(update_fields=("status", "response_code", "failure_reason", "updated_at"))
                _record_event(
                    locked,
                    SmsMessageEvent.EventType.FAILED,
                    previous_status=prev_status,
                    new_status=locked.status,
                    actor=actor,
                    message=locked.failure_reason,
                    payload=api_exc.response_data,
                )
                sms_failed.send(sender=cls, sms_message=locked, reason=locked.failure_reason)
            else:
                assert result is not None
                if result.status == "dry_run":
                    locked.status = SmsMessage.Status.DRY_RUN
                    event_type = SmsMessageEvent.EventType.DRY_RUN
                elif result.accepted:
                    locked.status = SmsMessage.Status.SENT
                    locked.sent_at = timezone.now()
                    event_type = SmsMessageEvent.EventType.SENT
                else:
                    locked.status = SmsMessage.Status.FAILED
                    event_type = SmsMessageEvent.EventType.FAILED

                locked.provider_message_id = result.provider_message_id
                locked.response_code = result.response_code
                locked.failure_reason = "" if result.accepted else str(result.message or "")[:500]
                locked.save(
                    update_fields=(
                        "status",
                        "provider_message_id",
                        "response_code",
                        "failure_reason",
                        "sent_at",
                        "updated_at",
                    )
                )
                _record_event(
                    locked,
                    event_type,
                    previous_status=prev_status,
                    new_status=locked.status,
                    actor=actor,
                    message=result.message,
                    payload=result.raw_response,
                )
                if result.accepted:
                    sms_sent.send(sender=cls, sms_message=locked, send_result=result)
                else:
                    sms_failed.send(sender=cls, sms_message=locked, reason=locked.failure_reason)

        if retry_exc is not None and raise_retryable:
            raise retry_exc
        return locked

    @classmethod
    def check_delivery_status(cls, sms_message: SmsMessage, *, actor: Any = None) -> SmsMessage:
        """Query delivery status from the provider if supported."""
        if not sms_message.provider_message_id:
            raise SmsStateError("این پیامک فاقد شناسه پیام در سرویس‌دهنده است.")
        provider = sms_message.provider_config.get_provider()
        if provider is None or not provider.supports_status_check:
            raise SmsConfigurationError("سرویس‌دهنده انتخاب‌شده از استعلام وضعیت پشتیبانی نمی‌کند.")

        status_result = provider.check_status(
            config=sms_message.provider_config.get_config(),
            provider_message_id=sms_message.provider_message_id,
        )
        with db_transaction.atomic():
            locked = SmsMessage.objects.select_for_update().get(pk=sms_message.pk)
            prev = locked.status
            if status_result.delivered:
                locked.status = SmsMessage.Status.DELIVERED
                locked.delivered_at = locked.delivered_at or timezone.now()
                event_type = SmsMessageEvent.EventType.DELIVERED
            elif status_result.status == "failed":
                locked.status = SmsMessage.Status.FAILED
                locked.failure_reason = status_result.message[:500]
                event_type = SmsMessageEvent.EventType.FAILED
            else:
                event_type = SmsMessageEvent.EventType.STATUS_CHECKED
            locked.response_code = status_result.response_code or locked.response_code
            locked.save(update_fields=("status", "delivered_at", "failure_reason", "response_code", "updated_at"))
            _record_event(
                locked,
                event_type,
                previous_status=prev,
                new_status=locked.status,
                actor=actor,
                message=status_result.message or f"وضعیت استعلام‌شده: {status_result.status}",
                payload=status_result.raw_response,
            )
            if status_result.delivered:
                sms_delivered.send(sender=cls, sms_message=locked, status_result=status_result)
            return locked

    @classmethod
    def check_device_status(
        cls,
        *,
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
    ) -> SmsDeviceStatusResult:
        """Query connected device availability from a supported provider."""
        cfg = provider_config or cls.resolve_provider(provider_slug)
        if not cfg.is_usable():
            raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{cfg.title}» فعال یا پیکربندی نشده است.")
        provider = cfg.get_provider()
        if provider is None or not provider.supports_device_status:
            raise SmsConfigurationError(f"سرویس‌دهنده «{cfg.title}» از استعلام وضعیت دستگاه پشتیبانی نمی‌کند.")
        return provider.check_device_status(config=cfg.get_config())

    @classmethod
    def import_customer_purchase_summaries(
        cls,
        *,
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
    ) -> PurchaseSummaryImportResult:
        """Import a single batch (1..100) of customer purchase summaries."""
        cfg = provider_config or cls.resolve_provider(provider_slug)
        if not cfg.is_usable():
            raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{cfg.title}» فعال یا پیکربندی نشده است.")
        provider = cfg.get_provider()
        if provider is None or not provider.supports_customer_purchase_summaries:
            raise SmsConfigurationError(
                f"سرویس‌دهنده «{cfg.title}» از همگام‌سازی خلاصه خرید مشتریان پشتیبانی نمی‌کند."
            )
        return provider.import_customer_purchase_summaries(
            config=cfg.get_config(),
            source_id=source_id,
            source_updated_at=source_updated_at,
            customers=customers,
        )

    @classmethod
    def complete_customer_purchase_summaries(
        cls,
        *,
        source_id: str,
        source_updated_at: datetime | str,
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
    ) -> dict[str, Any]:
        """Finalize a full customer purchase summary snapshot."""
        cfg = provider_config or cls.resolve_provider(provider_slug)
        if not cfg.is_usable():
            raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{cfg.title}» فعال یا پیکربندی نشده است.")
        provider = cfg.get_provider()
        if provider is None or not provider.supports_customer_purchase_summaries:
            raise SmsConfigurationError(
                f"سرویس‌دهنده «{cfg.title}» از همگام‌سازی خلاصه خرید مشتریان پشتیبانی نمی‌کند."
            )
        return provider.complete_customer_purchase_summaries(
            config=cfg.get_config(),
            source_id=source_id,
            source_updated_at=source_updated_at,
        )

    @classmethod
    def sync_customer_purchase_summaries(
        cls,
        *,
        source_id: str,
        source_updated_at: datetime | str,
        customers: Sequence[CustomerPurchaseSummary | dict[str, Any]],
        batch_size: int = 100,
        provider_slug: str | None = None,
        provider_config: SmsProviderConfig | None = None,
    ) -> PurchaseSummarySnapshotResult:
        """Batch-import all customers for a snapshot and complete it only if every batch succeeds."""
        cfg = provider_config or cls.resolve_provider(provider_slug)
        if not cfg.is_usable():
            raise SmsConfigurationError(f"سرویس‌دهنده پیامک «{cfg.title}» فعال یا پیکربندی نشده است.")
        provider = cfg.get_provider()
        if provider is None or not provider.supports_customer_purchase_summaries:
            raise SmsConfigurationError(
                f"سرویس‌دهنده «{cfg.title}» از همگام‌سازی خلاصه خرید مشتریان پشتیبانی نمی‌کند."
            )
        return provider.sync_customer_purchase_summaries(
            config=cfg.get_config(),
            source_id=source_id,
            source_updated_at=source_updated_at,
            customers=customers,
            batch_size=batch_size,
        )
