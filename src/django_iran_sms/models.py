"""Core database models for django-iran-sms."""

from __future__ import annotations

import secrets
import uuid
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from .fields import EncryptedJSONField
from .providers.registry import get_sms_provider, get_sms_provider_choices


def generate_sms_tracking_code() -> str:
    """Generate a compact human-readable tracking code for an SMS message."""
    return f"ISMS-{secrets.token_hex(6).upper()}"


class SmsProviderConfigQuerySet(models.QuerySet):
    def active(self) -> SmsProviderConfigQuerySet:
        return self.filter(is_active=True)

    def usable(self) -> list[SmsProviderConfig]:
        return [cfg for cfg in self.active().order_by("sort_order", "title") if cfg.is_usable()]


class SmsProviderConfig(models.Model):
    """Admin-configured SMS provider with editable endpoints and encrypted tokens."""

    provider = models.CharField(
        max_length=64,
        choices=get_sms_provider_choices,
        verbose_name="ارائه‌دهنده",
    )
    slug = models.SlugField(
        max_length=64,
        unique=True,
        verbose_name="شناسه یکتا",
        help_text="شناسه پایدار برای ارجاع برنامه‌نویسی (مانند bytea-sms یا kavenegar).",
    )
    title = models.CharField(max_length=120, verbose_name="عنوان نمایشی")
    is_active = models.BooleanField(default=False, db_index=True, verbose_name="فعال")
    is_default = models.BooleanField(default=False, verbose_name="پیش‌فرض")
    sort_order = models.PositiveSmallIntegerField(default=10, verbose_name="اولویت / ترتیب")
    public_settings = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="تنظیمات و نشانی‌ها (غیرمحرمانه)",
    )
    encrypted_credentials = EncryptedJSONField(
        default=dict,
        blank=True,
        verbose_name="توکن‌ها و کلیدهای رمزنگاری‌شده",
        help_text="در پایگاه داده به‌صورت رمزنگاری‌شده (MultiFernet) نگهداری می‌شود.",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")

    objects = SmsProviderConfigQuerySet.as_manager()

    class Meta:
        ordering = ("sort_order", "title")
        verbose_name = "پیکربندی سرویس‌دهنده پیامک"
        verbose_name_plural = "پیکربندی سرویس‌دهنده‌های پیامک"
        constraints = [
            models.UniqueConstraint(
                fields=("is_default",),
                condition=Q(is_default=True, is_active=True),
                name="iran_sms_single_active_default",
            ),
        ]

    def __str__(self) -> str:
        status = "فعال" if self.is_active else "غیرفعال"
        return f"{self.title} ({self.provider} - {status})"

    def get_provider(self):
        return get_sms_provider(self.provider)

    def get_config(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if isinstance(self.public_settings, dict):
            merged.update(self.public_settings)
        if isinstance(self.encrypted_credentials, dict):
            merged.update(self.encrypted_credentials)
        return merged

    def set_config(self, merged_config: dict[str, Any]) -> None:
        provider = self.get_provider()
        if provider is None:
            self.public_settings = dict(merged_config)
            self.encrypted_credentials = {}
            return
        public, secrets_dict = provider.split_config(merged_config)
        self.public_settings = public
        self.encrypted_credentials = secrets_dict

    def is_configured(self) -> bool:
        provider = self.get_provider()
        if provider is None:
            return False
        return provider.is_configured(self.get_config())

    def is_usable(self) -> bool:
        provider = self.get_provider()
        if not self.is_active or provider is None:
            return False
        return provider.is_configured(self.get_config())

    def clean(self) -> None:
        super().clean()
        provider = self.get_provider()
        if provider is None:
            raise ValidationError({"provider": "ارائه‌دهنده انتخاب‌شده معتبر نیست."})
        cleaned = provider.validate_config(self.get_config(), require_complete=self.is_active)
        self.set_config(cleaned)


class SmsMessageQuerySet(models.QuerySet):
    def for_object(self, obj: models.Model) -> SmsMessageQuerySet:
        ct = ContentType.objects.get_for_model(obj, for_concrete_model=False)
        return self.filter(content_type=ct, object_id=str(obj.pk))

    def by_external_reference(self, reference: str) -> SmsMessageQuerySet:
        return self.filter(external_reference=str(reference))

    def sent_or_delivered(self) -> SmsMessageQuerySet:
        return self.filter(status__in=(SmsMessage.Status.SENT, SmsMessage.Status.DELIVERED))


class SmsMessage(models.Model):
    """Persistent SMS record and delivery status linked generically to any outer entity."""

    class MessageType(models.TextChoices):
        PLAIN = "plain", "متن ساده"
        PATTERN = "pattern", "الگو / کد تایید (Pattern/OTP)"

    class Status(models.TextChoices):
        CREATED = "created", "ایجادشده"
        QUEUED = "queued", "در صف ارسال"
        SENT = "sent", "ارسال‌شده"
        DELIVERED = "delivered", "تحویل‌شده"
        FAILED = "failed", "ناموفق"
        DRY_RUN = "dry_run", "آزمایشی (Dry Run)"

    TERMINAL_STATUSES = frozenset({
        Status.DELIVERED,
        Status.FAILED,
        Status.DRY_RUN,
    })

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tracking_code = models.CharField(
        max_length=32,
        unique=True,
        default=generate_sms_tracking_code,
        db_index=True,
        verbose_name="کد رهگیری داخلی",
    )
    provider_config = models.ForeignKey(
        SmsProviderConfig,
        on_delete=models.PROTECT,
        related_name="messages",
        verbose_name="سرویس‌دهنده",
    )
    provider_code = models.CharField(max_length=64, db_index=True, verbose_name="کد ارائه‌دهنده")
    message_type = models.CharField(
        max_length=16,
        choices=MessageType.choices,
        default=MessageType.PLAIN,
        db_index=True,
        verbose_name="نوع پیامک",
    )
    recipient = models.CharField(max_length=20, db_index=True, verbose_name="شماره گیرنده")
    sender_line = models.CharField(max_length=32, blank=True, default="", verbose_name="شماره خط ارسال‌کننده")
    body = models.TextField(blank=True, default="", verbose_name="متن پیامک")
    pattern_code = models.CharField(max_length=120, blank=True, default="", verbose_name="کد / نام الگو")
    template_tokens = models.JSONField(default=dict, blank=True, verbose_name="پارامترهای الگو")
    is_sensitive = models.BooleanField(default=False, verbose_name="حاوی داده محرمانه (OTP)")

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.CREATED,
        db_index=True,
        verbose_name="وضعیت",
    )
    provider_message_id = models.CharField(
        max_length=160,
        blank=True,
        default="",
        db_index=True,
        verbose_name="شناسه پیام در سرویس‌دهنده",
    )
    response_code = models.CharField(max_length=80, blank=True, default="", verbose_name="کد پاسخ")
    failure_reason = models.CharField(max_length=500, blank=True, default="", verbose_name="شرح خطا")
    attempts_count = models.PositiveSmallIntegerField(default=0, verbose_name="تعداد تلاش ارسال")

    content_type = models.ForeignKey(
        ContentType,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="نوع موجودیت مرجع",
    )
    object_id = models.CharField(max_length=128, blank=True, default="", db_index=True, verbose_name="شناسه مرجع")
    related_object = GenericForeignKey("content_type", "object_id")
    external_reference = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="شماره ارجاع خارجی",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="iran_sms_messages",
        verbose_name="کاربر",
    )
    metadata = models.JSONField(default=dict, blank=True, verbose_name="متادیتای غیرمحرمانه")

    sent_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان ارسال")
    delivered_at = models.DateTimeField(null=True, blank=True, verbose_name="زمان تحویل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")

    objects = SmsMessageQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "پیامک"
        verbose_name_plural = "تاریخچه پیامک‌ها"
        indexes = [
            models.Index(fields=("content_type", "object_id"), name="iran_sms_msg_target_idx"),
            models.Index(fields=("status", "created_at"), name="iran_sms_msg_status_idx"),
            models.Index(fields=("provider_code", "created_at"), name="iran_sms_msg_prov_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.tracking_code} → {self.recipient} ({self.get_status_display()})"


class SmsMessageEvent(models.Model):
    """Append-only audit trail recording every SMS dispatch attempt and status change."""

    class EventType(models.TextChoices):
        CREATED = "created", "ایجاد پیامک"
        QUEUED = "queued", "ارسال به صف پردازش"
        DISPATCHED = "dispatched", "درخواست ارسال به سرویس‌دهنده"
        SENT = "sent", "ارسال موفق"
        DELIVERED = "delivered", "تحویل‌شده به گیرنده"
        STATUS_CHECKED = "status_checked", "استعلام وضعیت"
        RETRIED = "retried", "تلاش مجدد"
        FAILED = "failed", "خطای ارسال"
        DRY_RUN = "dry_run", "ثبت آزمایشی (Dry Run)"

    sms_message = models.ForeignKey(
        SmsMessage,
        on_delete=models.CASCADE,
        related_name="events",
        verbose_name="پیامک",
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices, verbose_name="نوع رویداد")
    previous_status = models.CharField(max_length=20, blank=True, default="", verbose_name="وضعیت قبلی")
    new_status = models.CharField(max_length=20, blank=True, default="", verbose_name="وضعیت جدید")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        verbose_name="عامل",
    )
    message = models.CharField(max_length=500, blank=True, default="", verbose_name="پیام")
    payload = models.JSONField(default=dict, blank=True, verbose_name="داده رویداد (پاک‌سازی‌شده)")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")

    class Meta:
        ordering = ("created_at", "id")
        verbose_name = "رویداد پیامک"
        verbose_name_plural = "رویدادهای پیامک"

    def __str__(self) -> str:
        return f"{self.sms_message.tracking_code} — {self.get_event_type_display()}"
