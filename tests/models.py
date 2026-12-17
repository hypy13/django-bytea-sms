from django.db import models

from django_iran_sms.mixins import SmsTargetMixin


class SampleOrder(SmsTargetMixin, models.Model):
    order_number = models.CharField(max_length=32, unique=True)
    mobile = models.CharField(max_length=16, default="09123456789")

    class Meta:
        app_label = "tests"
