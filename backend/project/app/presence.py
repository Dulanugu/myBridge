"""Who is actually connected right now.

A player with an open SSE stream is online: the browser opens one in
`base.html` for every page that can change, and django-eventstream writes a
keep-alive chunk every 20 seconds, which refreshes the cache key below. The
ordinary HTTP middleware refreshes it too, for pages that have no stream.

`ai_bot` only steps in for a seat whose player is *not* online. If the cache is
unavailable we fail closed (pretend they are online), because auto-playing a
card for someone who is watching would be worse than letting the hand wait.
"""

from __future__ import annotations

import logging

from django.core.cache import cache
from django.http import HttpRequest

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 75


def _key(player_pk: int) -> str:
    return f"app:presence:player:{player_pk}"


def mark_online(player_pk: int) -> None:
    try:
        cache.set(_key(player_pk), True, timeout=PRESENCE_TTL_SECONDS)
    except Exception:
        logger.exception("Could not record presence for player %s", player_pk)


def mark_offline(player_pk: int) -> None:
    try:
        cache.delete(_key(player_pk))
    except Exception:
        logger.exception("Could not clear presence for player %s", player_pk)


def is_online(player_pk: int) -> bool:
    try:
        return cache.get(_key(player_pk)) is not None
    except Exception:
        logger.exception("Could not read presence for player %s; assuming online", player_pk)
        return True


def player_pk_from_request(request: HttpRequest) -> int | None:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None

    player = getattr(user, "player", None)
    return player.pk if player is not None else None


class PresenceMiddleware:
    """Refresh the caller's presence on every authenticated request."""

    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest):
        if (player_pk := player_pk_from_request(request)) is not None:
            mark_online(player_pk)
        return self.get_response(request)
