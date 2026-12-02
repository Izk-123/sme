# core/services.py
"""
Deprecated multi-channel dispatcher.

The old file imported Twilio at module load, read TWILIO_* settings
that this project does not define, referenced
`notification.action_url` (the model has `url`), and used the
long-removed `NotificationPreference.sms_enabled` /
`whatsapp_enabled` fields. Any call to send_notification() would
either raise ImportError or AttributeError, which is why the old
signals.py wrapped it in try/except and every sale notification
silently failed.

Multi-channel messaging (WhatsApp Cloud API, message wallet, spending
caps) belongs to the planned "messaging" app per the SRS (SUB-09,
BO-03, NOT-02). Until that lands, this module is a deliberately empty
shim so any straggling import keeps working.
"""


def send_notification(notification) -> None:  # noqa: ANN001 — signature preserved for callers
    """
    Intentionally a no-op.

    Do not add delivery code here. The messaging app will own:
      * WhatsApp Cloud API calls (via settings.WHATSAPP_*)
      * Message-wallet spend tracking (SUB-09)
      * Per-business and per-plan quota checks
      * Retries and failure ledgers

    In-app notifications already work end-to-end via
    core.notifications.notify_user() (row + WebSocket push). That is
    the only channel this project actually delivers today.
    """
    return None