"""Django Admin registrations for SMS provider configuration and message audit history."""

from __future__ import annotations

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, path, reverse
from django.utils.html import format_html

from .crypto import mask_secret
from .exceptions import IranSmsError
from .forms import SmsProviderConfigAdminForm, TestSmsAdminForm
from .models import SmsMessage, SmsMessageEvent, SmsProviderConfig
from .services import SmsService


@admin.action(description="فعال‌سازی سرویس‌دهنده‌های انتخاب‌شده")
def activate_providers(modeladmin, request, queryset) -> None:
    activated = 0
    for cfg in queryset:
        cfg.is_active = True
        try:
            cfg.full_clean()
            if cfg.is_default:
                SmsProviderConfig.objects.exclude(pk=cfg.pk).update(is_default=False)
            cfg.save(update_fields=("is_active", "public_settings", "encrypted_credentials", "updated_at"))
            activated += 1
        except ValidationError as exc:
            modeladmin.message_user(
                request,
                f"فعال‌سازی «{cfg.title}» ممکن نیست: {exc}",
                level=messages.ERROR,
            )
    if activated:
        modeladmin.message_user(request, f"{activated} سرویس‌دهنده پیامک فعال شد.", level=messages.SUCCESS)


@admin.action(description="غیرفعال‌سازی سرویس‌دهنده‌های انتخاب‌شده")
def deactivate_providers(modeladmin, request, queryset) -> None:
    count = queryset.update(is_active=False, is_default=False)
    modeladmin.message_user(request, f"{count} سرویس‌دهنده پیامک غیرفعال شد.", level=messages.INFO)


@admin.action(description="ارسال پیامک آزمایشی با سرویس انتخاب‌شده")
def send_test_sms_action(modeladmin, request, queryset) -> HttpResponseRedirect | None:
    selected = list(queryset[:2])
    if len(selected) != 1:
        modeladmin.message_user(
            request,
            "لطفاً دقیقاً یک سرویس‌دهنده پیامک را برای ارسال آزمایشی انتخاب کنید.",
            level=messages.WARNING,
        )
        return None
    cfg = selected[0]
    url = reverse("admin:django_iran_sms_smsproviderconfig_test_send", args=[cfg.pk])
    return HttpResponseRedirect(url)


@admin.action(description="استعلام وضعیت اتصال دستگاه‌های سرویس انتخاب‌شده")
def check_device_status_action(modeladmin, request, queryset) -> None:
    for cfg in queryset:
        try:
            res = SmsService.check_device_status(provider_config=cfg)
        except IranSmsError as exc:
            modeladmin.message_user(
                request,
                f"خطا در استعلام وضعیت دستگاه برای «{cfg.title}»: {exc}",
                level=messages.ERROR,
            )
            continue

        status_label = "آنلاین" if res.online else "آفلاین"
        multi_label = "پشتیبانی از چند دستگاه" if res.supports_multiple_devices else "تک‌دستگاه"
        level = messages.SUCCESS if res.online else messages.WARNING
        modeladmin.message_user(
            request,
            f"وضعیت «{cfg.title}»: {status_label} — دستگاه‌های متصل: {res.connected_devices} ({multi_label})",
            level=level,
        )


@admin.register(SmsProviderConfig)
class SmsProviderConfigAdmin(admin.ModelAdmin):
    form = SmsProviderConfigAdminForm
    list_display = (
        "title",
        "slug",
        "provider",
        "is_active",
        "is_default",
        "configured_badge",
        "dry_run_badge",
        "sort_order",
        "test_send_link",
        "updated_at",
    )
    list_display_links = ("title", "slug")
    list_filter = ("provider", "is_active", "is_default")
    search_fields = ("title", "slug", "provider")
    ordering = ("sort_order", "title")
    readonly_fields = ("masked_credentials_preview", "created_at", "updated_at")
    actions = (activate_providers, deactivate_providers, send_test_sms_action, check_device_status_action)

    def get_urls(self):
        custom_urls = [
            path(
                "<path:object_id>/test-send/",
                self.admin_site.admin_view(self.test_send_view),
                name="django_iran_sms_smsproviderconfig_test_send",
            ),
        ]
        return custom_urls + super().get_urls()

    def test_send_view(self, request, object_id: str):
        if not self.has_change_permission(request):
            raise PermissionDenied
        cfg = get_object_or_404(SmsProviderConfig, pk=object_id)

        if request.method == "POST":
            form = TestSmsAdminForm(request.POST)
            if form.is_valid():
                cleaned = form.cleaned_data
                try:
                    if cleaned["message_type"] == "pattern":
                        sms_msg = SmsService.send_pattern(
                            recipient=cleaned["recipient"],
                            pattern_code=cleaned["pattern_code"],
                            tokens=cleaned.get("parsed_tokens", {}),
                            provider_config=cfg,
                            actor=request.user,
                        )
                    else:
                        sms_msg = SmsService.send_sms(
                            recipient=cleaned["recipient"],
                            message=cleaned["message"],
                            provider_config=cfg,
                            actor=request.user,
                        )
                    level = (
                        messages.SUCCESS
                        if sms_msg.status in (SmsMessage.Status.SENT, SmsMessage.Status.DRY_RUN)
                        else messages.ERROR
                    )
                    self.message_user(
                        request,
                        f"پیامک آزمایشی ثبت شد — کد رهگیری: {sms_msg.tracking_code} | وضعیت: {sms_msg.get_status_display()}"
                        + (f" | خطا: {sms_msg.failure_reason}" if sms_msg.failure_reason else ""),
                        level=level,
                    )
                    return HttpResponseRedirect(
                        reverse("admin:django_iran_sms_smsmessage_change", args=[sms_msg.pk])
                    )
                except IranSmsError as exc:
                    self.message_user(request, f"خطا در ارسال پیامک آزمایشی: {exc}", level=messages.ERROR)
        else:
            form = TestSmsAdminForm()

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "provider_config": cfg,
            "form": form,
            "title": f"ارسال پیامک آزمایشی — {cfg.title}",
        }
        return TemplateResponse(request, "admin/django_iran_sms/test_send.html", context)

    def get_form(self, request, obj=None, change=False, **kwargs):
        # Dynamic cfg_* fields are injected in SmsProviderConfigAdminForm.__init__,
        # not as model fields or declared_fields, so modelform_factory must only
        # validate the concrete Meta.fields.
        if kwargs.get("fields") is not None:
            kwargs["fields"] = [f for f in kwargs["fields"] if not f.startswith("cfg_")]
        else:
            kwargs["fields"] = SmsProviderConfigAdminForm.Meta.fields
        return super().get_form(request, obj, change=change, **kwargs)

    def get_fieldsets(self, request, obj=None):
        form_instance = self.form(instance=obj)
        dynamic_fields = tuple(form_instance.dynamic_field_names)

        fieldsets = [
            (
                "اطلاعات پایه سرویس‌دهنده",
                {
                    "fields": (
                        "provider",
                        "slug",
                        "title",
                        "is_active",
                        "is_default",
                        "sort_order",
                    )
                },
            ),
        ]
        if dynamic_fields:
            fieldsets.append(
                (
                    "نشانی‌ها (Endpoints)، شماره خط و توکن‌های امنیتی (ذخیره‌سازی رمزنگاری‌شده در پایگاه داده)",
                    {"fields": dynamic_fields},
                )
            )
        fieldsets.append(
            (
                "وضعیت رمزنگاری و زمان‌بندی",
                {
                    "fields": ("masked_credentials_preview", "created_at", "updated_at"),
                    "classes": ("collapse",),
                },
            )
        )
        return tuple(fieldsets)

    @admin.display(boolean=True, description="پیکربندی کامل")
    def configured_badge(self, obj: SmsProviderConfig) -> bool:
        return obj.is_configured()

    @admin.display(boolean=True, description="آزمایشی (Dry Run)")
    def dry_run_badge(self, obj: SmsProviderConfig) -> bool:
        return bool((obj.public_settings or {}).get("dry_run"))

    @admin.display(description="آزمایش ارسال")
    def test_send_link(self, obj: SmsProviderConfig) -> str:
        url = reverse("admin:django_iran_sms_smsproviderconfig_test_send", args=[obj.pk])
        return format_html('<a class="button" href="{}">ارسال آزمایشی</a>', url)

    @admin.display(description="خلاصه توکن‌های ذخیره‌شده")
    def masked_credentials_preview(self, obj: SmsProviderConfig) -> str:
        if not obj or not obj.pk:
            return "پس از ذخیره نمایش داده می‌شود."
        creds = obj.encrypted_credentials or {}
        if not creds:
            return "هیچ توکن یا کلید محرمانه‌ای ثبت نشده است."
        lines = [f"{key}: {mask_secret(value) if value else '—'}" for key, value in creds.items()]
        return format_html("<pre style='margin:0'>{}</pre>", "\n".join(lines))

    def save_model(self, request, obj: SmsProviderConfig, form, change: bool) -> None:
        if obj.is_active and obj.is_default:
            SmsProviderConfig.objects.exclude(pk=obj.pk).update(is_default=False)
        super().save_model(request, obj, form, change)


class SmsMessageEventInline(admin.TabularInline):
    model = SmsMessageEvent
    extra = 0
    can_delete = False
    fields = ("created_at", "event_type", "previous_status", "new_status", "actor", "message", "payload")
    readonly_fields = fields
    ordering = ("created_at", "id")

    def has_add_permission(self, request, obj=None) -> bool:
        return False


@admin.action(description="تلاش مجدد برای پیامک‌های ناموفق")
def retry_failed_messages(modeladmin, request, queryset) -> None:
    retried = 0
    for sms_msg in queryset:
        if sms_msg.status != SmsMessage.Status.FAILED:
            continue
        try:
            SmsService.dispatch_message(sms_msg.pk, actor=request.user)
            retried += 1
        except IranSmsError as exc:
            modeladmin.message_user(request, f"خطا برای {sms_msg.tracking_code}: {exc}", level=messages.ERROR)
    if retried:
        modeladmin.message_user(request, f"{retried} پیامک دوباره ارسال شد.", level=messages.SUCCESS)


@admin.action(description="استعلام وضعیت تحویل از سرویس‌دهنده")
def refresh_delivery_status(modeladmin, request, queryset) -> None:
    checked = 0
    for sms_msg in queryset.select_related("provider_config"):
        if not sms_msg.provider_message_id:
            continue
        try:
            SmsService.check_delivery_status(sms_msg, actor=request.user)
            checked += 1
        except IranSmsError as exc:
            modeladmin.message_user(request, f"خطا برای {sms_msg.tracking_code}: {exc}", level=messages.ERROR)
    if checked:
        modeladmin.message_user(request, f"وضعیت {checked} پیامک استعلام شد.", level=messages.INFO)


@admin.register(SmsMessage)
class SmsMessageAdmin(admin.ModelAdmin):
    list_display = (
        "tracking_code",
        "recipient",
        "message_type",
        "provider_code",
        "status",
        "provider_message_id",
        "attempts_count",
        "related_object_link",
        "created_at",
        "sent_at",
    )
    list_filter = ("status", "message_type", "provider_code", "is_sensitive", "created_at")
    search_fields = (
        "tracking_code",
        "recipient",
        "provider_message_id",
        "external_reference",
        "pattern_code",
        "object_id",
    )
    list_select_related = ("provider_config", "content_type", "owner")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    inlines = (SmsMessageEventInline,)
    actions = (retry_failed_messages, refresh_delivery_status)
    readonly_fields = tuple(field.name for field in SmsMessage._meta.fields) + ("related_object_link",)
    fieldsets = (
        (
            "هویت و سرویس‌دهنده",
            {
                "fields": (
                    "id",
                    "tracking_code",
                    "provider_config",
                    "provider_code",
                    "message_type",
                    "external_reference",
                    "related_object_link",
                    "owner",
                )
            },
        ),
        (
            "محتوای پیامک",
            {
                "fields": (
                    "recipient",
                    "sender_line",
                    "body",
                    "pattern_code",
                    "template_tokens",
                    "is_sensitive",
                )
            },
        ),
        (
            "وضعیت و پاسخ سرویس‌دهنده",
            {
                "fields": (
                    "status",
                    "provider_message_id",
                    "response_code",
                    "failure_reason",
                    "attempts_count",
                )
            },
        ),
        (
            "متادیتا و زمان‌بندی",
            {
                "fields": ("metadata", "sent_at", "delivered_at", "created_at", "updated_at"),
                "classes": ("collapse",),
            },
        ),
    )

    @admin.display(description="موجودیت مرجع")
    def related_object_link(self, obj: SmsMessage) -> str:
        if not obj or not obj.content_type_id or not obj.object_id:
            return "—"
        ct = obj.content_type
        label = f"{ct.app_label}.{ct.model} #{obj.object_id}"
        try:
            url = reverse(f"admin:{ct.app_label}_{ct.model}_change", args=[obj.object_id])
            return format_html('<a href="{}">{}</a>', url, label)
        except NoReverseMatch:
            return label

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
