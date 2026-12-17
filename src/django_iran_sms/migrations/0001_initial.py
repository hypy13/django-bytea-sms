"""Initial schema for django-iran-sms."""

from __future__ import annotations

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q

import django_iran_sms.fields
import django_iran_sms.models
import django_iran_sms.providers.registry


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SmsProviderConfig",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "provider",
                    models.CharField(
                        choices=django_iran_sms.providers.registry.get_sms_provider_choices,
                        max_length=64,
                        verbose_name="ارائه‌دهنده",
                    ),
                ),
                (
                    "slug",
                    models.SlugField(
                        help_text="شناسه پایدار برای ارجاع برنامه‌نویسی (مانند bytea-sms یا kavenegar).",
                        max_length=64,
                        unique=True,
                        verbose_name="شناسه یکتا",
                    ),
                ),
                ("title", models.CharField(max_length=120, verbose_name="عنوان نمایشی")),
                ("is_active", models.BooleanField(db_index=True, default=False, verbose_name="فعال")),
                ("is_default", models.BooleanField(default=False, verbose_name="پیش‌فرض")),
                ("sort_order", models.PositiveSmallIntegerField(default=10, verbose_name="اولویت / ترتیب")),
                (
                    "public_settings",
                    models.JSONField(blank=True, default=dict, verbose_name="تنظیمات و نشانی‌ها (غیرمحرمانه)"),
                ),
                (
                    "encrypted_credentials",
                    django_iran_sms.fields.EncryptedJSONField(
                        blank=True,
                        default=dict,
                        help_text="در پایگاه داده به‌صورت رمزنگاری‌شده (MultiFernet) نگهداری می‌شود.",
                        verbose_name="توکن‌ها و کلیدهای رمزنگاری‌شده",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")),
            ],
            options={
                "verbose_name": "پیکربندی سرویس‌دهنده پیامک",
                "verbose_name_plural": "پیکربندی سرویس‌دهنده‌های پیامک",
                "ordering": ("sort_order", "title"),
            },
        ),
        migrations.AddConstraint(
            model_name="smsproviderconfig",
            constraint=models.UniqueConstraint(
                condition=Q(is_default=True, is_active=True),
                fields=("is_default",),
                name="iran_sms_single_active_default",
            ),
        ),
        migrations.CreateModel(
            name="SmsMessage",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                (
                    "tracking_code",
                    models.CharField(
                        db_index=True,
                        default=django_iran_sms.models.generate_sms_tracking_code,
                        max_length=32,
                        unique=True,
                        verbose_name="کد رهگیری داخلی",
                    ),
                ),
                ("provider_code", models.CharField(db_index=True, max_length=64, verbose_name="کد ارائه‌دهنده")),
                (
                    "message_type",
                    models.CharField(
                        choices=[("plain", "متن ساده"), ("pattern", "الگو / کد تایید (Pattern/OTP)")],
                        db_index=True,
                        default="plain",
                        max_length=16,
                        verbose_name="نوع پیامک",
                    ),
                ),
                ("recipient", models.CharField(db_index=True, max_length=20, verbose_name="شماره گیرنده")),
                (
                    "sender_line",
                    models.CharField(blank=True, default="", max_length=32, verbose_name="شماره خط ارسال‌کننده"),
                ),
                ("body", models.TextField(blank=True, default="", verbose_name="متن پیامک")),
                ("pattern_code", models.CharField(blank=True, default="", max_length=120, verbose_name="کد / نام الگو")),
                ("template_tokens", models.JSONField(blank=True, default=dict, verbose_name="پارامترهای الگو")),
                ("is_sensitive", models.BooleanField(default=False, verbose_name="حاوی داده محرمانه (OTP)")),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("created", "ایجادشده"),
                            ("queued", "در صف ارسال"),
                            ("sent", "ارسال‌شده"),
                            ("delivered", "تحویل‌شده"),
                            ("failed", "ناموفق"),
                            ("dry_run", "آزمایشی (Dry Run)"),
                        ],
                        db_index=True,
                        default="created",
                        max_length=20,
                        verbose_name="وضعیت",
                    ),
                ),
                (
                    "provider_message_id",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        default="",
                        max_length=160,
                        verbose_name="شناسه پیام در سرویس‌دهنده",
                    ),
                ),
                ("response_code", models.CharField(blank=True, default="", max_length=80, verbose_name="کد پاسخ")),
                ("failure_reason", models.CharField(blank=True, default="", max_length=500, verbose_name="شرح خطا")),
                ("attempts_count", models.PositiveSmallIntegerField(default=0, verbose_name="تعداد تلاش ارسال")),
                ("object_id", models.CharField(blank=True, db_index=True, default="", max_length=128, verbose_name="شناسه مرجع")),
                (
                    "external_reference",
                    models.CharField(blank=True, db_index=True, default="", max_length=128, verbose_name="شماره ارجاع خارجی"),
                ),
                ("metadata", models.JSONField(blank=True, default=dict, verbose_name="متادیتای غیرمحرمانه")),
                ("sent_at", models.DateTimeField(blank=True, null=True, verbose_name="زمان ارسال")),
                ("delivered_at", models.DateTimeField(blank=True, null=True, verbose_name="زمان تحویل")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="تاریخ ایجاد")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="آخرین ویرایش")),
                (
                    "content_type",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="contenttypes.contenttype",
                        verbose_name="نوع موجودیت مرجع",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="iran_sms_messages",
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="کاربر",
                    ),
                ),
                (
                    "provider_config",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="messages",
                        to="django_iran_sms.smsproviderconfig",
                        verbose_name="سرویس‌دهنده",
                    ),
                ),
            ],
            options={
                "verbose_name": "پیامک",
                "verbose_name_plural": "تاریخچه پیامک‌ها",
                "ordering": ("-created_at",),
            },
        ),
        migrations.AddIndex(
            model_name="smsmessage",
            index=models.Index(fields=("content_type", "object_id"), name="iran_sms_msg_target_idx"),
        ),
        migrations.AddIndex(
            model_name="smsmessage",
            index=models.Index(fields=("status", "created_at"), name="iran_sms_msg_status_idx"),
        ),
        migrations.AddIndex(
            model_name="smsmessage",
            index=models.Index(fields=("provider_code", "created_at"), name="iran_sms_msg_prov_idx"),
        ),
        migrations.CreateModel(
            name="SmsMessageEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "event_type",
                    models.CharField(
                        choices=[
                            ("created", "ایجاد پیامک"),
                            ("queued", "ارسال به صف پردازش"),
                            ("dispatched", "درخواست ارسال به سرویس‌دهنده"),
                            ("sent", "ارسال موفق"),
                            ("delivered", "تحویل‌شده به گیرنده"),
                            ("status_checked", "استعلام وضعیت"),
                            ("retried", "تلاش مجدد"),
                            ("failed", "خطای ارسال"),
                            ("dry_run", "ثبت آزمایشی (Dry Run)"),
                        ],
                        max_length=32,
                        verbose_name="نوع رویداد",
                    ),
                ),
                ("previous_status", models.CharField(blank=True, default="", max_length=20, verbose_name="وضعیت قبلی")),
                ("new_status", models.CharField(blank=True, default="", max_length=20, verbose_name="وضعیت جدید")),
                ("message", models.CharField(blank=True, default="", max_length=500, verbose_name="پیام")),
                ("payload", models.JSONField(blank=True, default=dict, verbose_name="داده رویداد (پاک‌سازی‌شده)")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="زمان ثبت")),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to=settings.AUTH_USER_MODEL,
                        verbose_name="عامل",
                    ),
                ),
                (
                    "sms_message",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="django_iran_sms.smsmessage",
                        verbose_name="پیامک",
                    ),
                ),
            ],
            options={
                "verbose_name": "رویداد پیامک",
                "verbose_name_plural": "رویدادهای پیامک",
                "ordering": ("created_at", "id"),
            },
        ),
    ]
