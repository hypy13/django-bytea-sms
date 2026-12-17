"""Optional model mixin enabling any outer Django model to query its SMS history."""

from __future__ import annotations

from django.contrib.contenttypes.fields import GenericRelation
from django.db import models


class SmsTargetMixin(models.Model):
    """Attach a reverse GenericRelation to SmsMessage on any outer model."""

    sms_messages = GenericRelation(
        "django_iran_sms.SmsMessage",
        content_type_field="content_type",
        object_id_field="object_id",
        related_query_name="%(app_label)s_%(class)s",
    )

    class Meta:
        abstract = True

    @property
    def latest_sms_message(self):
        return self.sms_messages.order_by("-created_at").first()
