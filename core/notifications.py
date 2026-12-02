# core/notifications.py
"""
The sender half of the WebSocket notification loop.

Consumers (core/consumers.py) can only forward events they are told
about. This module is the thing that tells them.

Two invariants:

  * The Notification row is written BEFORE the channel-layer send.
    A browser that misses the WebSocket event still sees the row on
    next page load.

  * A channel-layer failure is logged, not raised. Real-time is a
    nice-to-have; the row is already saved and the business action
    that triggered the notification has already succeeded.

Payload shape (kept stable for the front end):

    {
        "type": "send_notification",
        "notification_id": <int>,   # canonical key
        "id": <int>,                # deprecated alias, same value
        "title": <str>,
        "message": <str>,
        "level": <str>,             # info | success | warning | danger
        "url": <str>,               # may be ""
    }

The "id" alias exists so old JS that reads event.id keeps working.
Remove it once the front end only reads event.notification_id.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from .models import Notification

logger = logging.getLogger(__name__)


def notify_user(user, title, message="", level="info", url=""):
    """
    Create a Notification row for `user` and push it over WebSocket.

    Returns the Notification instance so callers can read its pk.
    Never raises for transport failures — see module docstring.
    """
    notification = Notification.objects.create(
        recipient=user,
        title=title,
        message=message,
        level=level,
        url=url,
    )

    channel_layer = get_channel_layer()
    if channel_layer is None:
        # InMemory layer in dev is fine; no Redis is not fatal.
        return notification

    try:
        async_to_sync(channel_layer.group_send)(
            f"user_{user.id}",
            {
                "type": "send_notification",
                "notification_id": notification.id,
                "id": notification.id,  # deprecated — see module docstring
                "title": title,
                "message": message,
                "level": level,
                "url": url,
            },
        )
    except Exception:
        logger.exception(
            "Failed to push live notification to user %s (notif %s)",
            user.id,
            notification.id,
        )

    return notification