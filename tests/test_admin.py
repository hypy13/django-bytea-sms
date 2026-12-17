"""Tests for schema-driven Django Admin forms, secret masking, and test-SMS view."""

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, TestCase
from django.urls import reverse

from django_iran_sms.admin import SmsProviderConfigAdmin
from django_iran_sms.forms import SmsProviderConfigAdminForm
from django_iran_sms.models import SmsMessage, SmsProviderConfig


class SmsAdminTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.staff = get_user_model().objects.create_superuser(username="admin", email="a@b.com", password="pw")

    def test_admin_form_masks_and_preserves_existing_api_key_and_saves_endpoints(self):
        cfg = SmsProviderConfig.objects.get(slug="bytea-sms")
        cfg.set_config(
            {
                "api_key": "bytea_live_secret_9999",
                "base_url": "https://club.bytea.ir",
                "send_endpoint": "/api/v1/sms/send",
                "pattern_endpoint": "/api/v1/sms/pattern",
                "status_endpoint": "/api/v1/sms/status",
                "auth_header": "Authorization",
                "auth_prefix": "Bearer",
                "sender_number": "30009999",
                "dry_run": True,
                "timeout_seconds": 15,
            }
        )
        cfg.save()

        form_render = SmsProviderConfigAdminForm(instance=cfg)
        rendered_html = form_render.as_p()
        self.assertNotIn("bytea_live_secret_9999", rendered_html)
        self.assertIn("9999", rendered_html)

        form_submit = SmsProviderConfigAdminForm(
            data={
                "provider": cfg.provider,
                "slug": cfg.slug,
                "title": "بایتا اس‌ام‌اس ویرایش‌شده",
                "is_active": "on",
                "is_default": "on",
                "sort_order": 1,
                "cfg_api_key": "",
                "cfg_base_url": "https://club.bytea.ir",
                "cfg_send_endpoint": "/v2/send",
                "cfg_pattern_endpoint": "/v2/pattern",
                "cfg_status_endpoint": "/v2/status",
                "cfg_auth_header": "X-API-Key",
                "cfg_auth_prefix": "",
                "cfg_sender_number": "50001234",
                "cfg_dry_run": "on",
                "cfg_timeout_seconds": 20,
            },
            instance=cfg,
        )
        self.assertTrue(form_submit.is_valid(), form_submit.errors)
        saved = form_submit.save()
        saved_cfg = saved.get_config()
        self.assertEqual(saved_cfg["api_key"], "bytea_live_secret_9999")
        self.assertEqual(saved_cfg["send_endpoint"], "/v2/send")
        self.assertEqual(saved_cfg["auth_header"], "X-API-Key")
        self.assertEqual(saved_cfg["sender_number"], "50001234")
        self.assertTrue(saved.is_active)

    def test_admin_cannot_activate_unconfigured_provider(self):
        cfg = SmsProviderConfig.objects.get(slug="kavenegar")
        form = SmsProviderConfigAdminForm(
            data={
                "provider": cfg.provider,
                "slug": cfg.slug,
                "title": cfg.title,
                "is_active": "on",
                "sort_order": 2,
                "cfg_api_key": "",
                "cfg_base_url": "https://api.kavenegar.com/v1",
                "cfg_send_endpoint": "/{api_key}/sms/send.json",
                "cfg_timeout_seconds": 15,
            },
            instance=cfg,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("cfg_api_key", form.errors)

    def test_admin_clear_secret_checkbox_clears_api_key(self):
        cfg = SmsProviderConfig.objects.get(slug="kavenegar")
        cfg.set_config(
            {
                "api_key": "kav-token-1234",
                "base_url": "https://api.kavenegar.com/v1",
                "send_endpoint": "/{api_key}/sms/send.json",
            }
        )
        cfg.save()

        form = SmsProviderConfigAdminForm(
            data={
                "provider": cfg.provider,
                "slug": cfg.slug,
                "title": cfg.title,
                "is_active": "",
                "sort_order": 2,
                "cfg_api_key": "",
                "cfg_clear_api_key": "on",
                "cfg_base_url": "https://api.kavenegar.com/v1",
                "cfg_send_endpoint": "/{api_key}/sms/send.json",
                "cfg_timeout_seconds": 15,
            },
            instance=cfg,
        )
        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.get_config().get("api_key"), "")

    def test_admin_test_send_view_dispatches_dry_run_message(self):
        cfg = SmsProviderConfig.objects.get(slug="bytea-sms")
        cfg.set_config(
            {
                "api_key": "bytea-test-key",
                "base_url": "https://club.bytea.ir",
                "send_endpoint": "/api/v1/sms/send",
                "dry_run": True,
            }
        )
        cfg.is_active = True
        cfg.save()

        self.client.force_login(self.staff)
        url = reverse("admin:django_iran_sms_smsproviderconfig_test_send", args=[cfg.pk])
        resp = self.client.post(
            url,
            data={
                "recipient": "09123456789",
                "message_type": "plain",
                "message": "تست از پنل ادمین",
            },
        )
        self.assertEqual(resp.status_code, 302)
        msg = SmsMessage.objects.get()
        self.assertEqual(msg.status, SmsMessage.Status.DRY_RUN)
        self.assertEqual(msg.recipient, "09123456789")

        provider_admin = SmsProviderConfigAdmin(SmsProviderConfig, AdminSite())
        req = self.factory.get("/admin/")
        req.user = self.staff
        req.session = {}
        setattr(req, "_messages", FallbackStorage(req))
        self.assertGreaterEqual(len(provider_admin.get_fieldsets(req, cfg)), 3)

    def test_admin_change_view_renders_and_saves_dynamic_fields(self):
        cfg = SmsProviderConfig.objects.get(slug="bytea-sms")
        self.client.force_login(self.staff)
        url = reverse("admin:django_iran_sms_smsproviderconfig_change", args=[cfg.pk])

        get_resp = self.client.get(url)
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, "cfg_api_key")

        post_resp = self.client.post(
            url,
            data={
                "provider": cfg.provider,
                "slug": cfg.slug,
                "title": cfg.title,
                "is_active": "on",
                "is_default": "on",
                "sort_order": str(cfg.sort_order),
                "cfg_api_key": "admin-view-secret-key",
                "cfg_base_url": "https://club.bytea.ir",
                "cfg_send_endpoint": "/api/v1/sms/send",
                "cfg_auth_header": "X-API-Key",
                "cfg_dry_run": "on",
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        cfg.refresh_from_db()
        self.assertTrue(cfg.is_active)
        self.assertEqual(cfg.get_config().get("api_key"), "admin-view-secret-key")
