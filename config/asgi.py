# config/asgi.py
"""
ASGI entry point for ChumaFlow.

Serves HTTP and (authenticated) WebSocket traffic.

The WebSocket branch is wrapped in AllowedHostsOriginValidator.
Without it, any web page in a user's browser can open a
cross-origin WebSocket to /ws/notifications/ and — because session
cookies travel with the handshake — read that user's notifications.
This is Cross-Site WebSocket Hijacking (CSWSH). Django's HTTP stack
has CSRF; the WebSocket handshake does not, so the validator is what
provides the equivalent check.

DEPLOYMENT NOTE: gunicorn alone does not speak WebSocket. Run an
ASGI worker in front of these URLs:

    gunicorn config.asgi:application -k uvicorn.workers.UvicornWorker ...

or Daphne. In nginx, add for /ws/:

    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;

Without those two lines, the browser sees a 200 instead of 101 and
the client retries in a loop. See the SRS §5.6 (Deployment).
"""

import os

from django.core.asgi import get_asgi_application

# 1. Settings must be loaded before importing anything that touches models.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_asgi_app = get_asgi_application()

# 2. Import Channels AFTER Django is ready.
from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator

import core.routing

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": AllowedHostsOriginValidator(
        AuthMiddlewareStack(
            URLRouter(core.routing.websocket_urlpatterns)
        )
    ),
})