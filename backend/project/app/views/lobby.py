from __future__ import annotations

import json
import logging

from django.db import models as django_models
from django.http import HttpResponse, HttpResponseBadRequest
from django.template.response import TemplateResponse
from django.utils import timezone

import app.models
import app.visibility
from app.models import Message, Player

from .misc import logged_in_as_player_required

logger = logging.getLogger(__name__)


def _open_tournaments():
    return (
        app.models.Tournament.objects.incompletes()
        .filter(is_private=False, signup_deadline__gte=timezone.now())
        .annotate(signup_count=django_models.Count("tournamentsignup"))
        .order_by("signup_deadline")[:10]
    )


def _my_rooms(viewer: Player | None) -> list[app.models.Tournament]:
    if viewer is None:
        return []
    pks = [viewer.pk]
    if viewer.partner_id is not None:
        pks.append(viewer.partner_id)
    seat_room_pks = app.models.RoomSeat.objects.filter(player=viewer).values_list(
        "tournament_id", flat=True
    )
    return list(
        app.models.Tournament.objects.incompletes()
        .filter(is_private=True)
        .filter(
            django_models.Q(tournamentsignup__player_id__in=pks)
            | django_models.Q(pk__in=seat_room_pks)
        )
        .distinct()
        .order_by("-display_number")
    )


def _hands_in_progress(
    viewer: Player | None, *, viewer_is_admin: bool = False
) -> list[app.models.Hand]:
    rv = []
    for hand in (
        app.models.Hand.objects.filter(
            is_complete=False,
            abandoned_because__isnull=True,
            board__tournament__completed_at__isnull=True,
        )
        .select_related("board__tournament")
        .order_by("-last_action_time")[:12]
    ):
        if not viewer_is_admin:
            access = app.visibility.hand_access(hand=hand, viewer=viewer)
            if access.mode is app.visibility.HandViewMode.forbidden:
                continue
        rv.append(hand)
    return rv


def _viewer(request) -> Player | None:
    return getattr(request.user, "player", None)


def lobby(request) -> HttpResponse:
    """大厅：公开比赛、我的房间、正在进行的牌桌。

    “房间”是私人比赛（`Tournament.is_private`），靠邀请码加入，见 `views/rooms.py`。
    大厅不列出它们，只列出你自己已经加入的那些。

    三个列表各自轮询自己的片段（见 `templates/lobby.html`），所以别人开房间、
    报名、开赛时这里会自己更新，不用手动刷新。
    """
    viewer = _viewer(request)
    context = {
        "open_tournaments": _open_tournaments(),
        "my_rooms": _my_rooms(viewer),
        "hands_in_progress": _hands_in_progress(
            viewer, viewer_is_admin=bool(getattr(request.user, "is_staff", False))
        ),
        "has_player": viewer is not None,
    }
    return TemplateResponse(request=request, template="lobby.html", context=context)


def lobby_my_rooms_view(request) -> HttpResponse:
    """The "我的房间" panel, re-fetched by htmx every few seconds."""
    return TemplateResponse(
        request=request,
        template="lobby-rooms-partial.html",
        context={"my_rooms": _my_rooms(_viewer(request))},
    )


def lobby_open_tournaments_view(request) -> HttpResponse:
    return TemplateResponse(
        request=request,
        template="lobby-tournaments-partial.html",
        context={"open_tournaments": _open_tournaments()},
    )


def lobby_hands_view(request) -> HttpResponse:
    return TemplateResponse(
        request=request,
        template="lobby-hands-partial.html",
        context={
            "hands_in_progress": _hands_in_progress(
                _viewer(request),
                viewer_is_admin=bool(getattr(request.user, "is_staff", False)),
            )
        },
    )


# TODO -- I don't think anyone listens for these
@logged_in_as_player_required(redirect=False)
def send_lobby_message(request):
    if request.method == "POST":
        try:
            payload = json.loads(request.body or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return HttpResponseBadRequest("留言得是 JSON。")
        message = payload.get("message") if isinstance(payload, dict) else None
        if not isinstance(message, str):
            return HttpResponseBadRequest("留言得是文字。")

        # Creating the message is enough; the app_message trigger drives the
        # broadcast (see docs/README.listen-notify.md).
        Message.create_lobby_message(
            from_player=Player.objects.get_from_user(request.user),
            message=message,
        )
    return HttpResponse()
