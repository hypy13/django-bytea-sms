"""Django signals emitted during the SMS lifecycle."""

from django.dispatch import Signal

# Sent when a message is queued for async dispatch.
# Provides: sms_message
sms_queued = Signal()

# Sent after a provider accepts a message (including dry_run if emitted or live send).
# Provides: sms_message, send_result
sms_sent = Signal()

# Sent when delivery status is confirmed as delivered.
# Provides: sms_message, status_result
sms_delivered = Signal()

# Sent when sending fails permanently or exhausts provider dispatch.
# Provides: sms_message, reason
sms_failed = Signal()
