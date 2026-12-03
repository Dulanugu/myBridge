from __future__ import annotations

import json
import logging

from django.db import models as django_models
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.utils import timezone

import app.models
import app.visibility
from app.models import Message, Player

from .misc import logged_in_as_player_required

logger = logging.getLogger(__name__)


def lobby(request) -> HttpResponse:
    """大厅：公开比赛、我的房间、正在进行的牌桌。

    “房间”是私人比赛（`Tournament.is_private`），靠邀请码加入，见 `views/rooms.py`。
    大厅不列出它们，只列出你自己已经加入的那些。
    """
    viewer: Player | None = getattr(request.user, "player", None)
    now = timezone.now()

    open_tournaments = (
        app.models.Tournament.objects.incompletes()
        .filter(is_private=False, signup_deadline__gte=now)
        .annotate(signup_count=django_models.Count("tournamentsignup"))
        .order_by("signup_deadline")[:10]
    )

    my_rooms = []
    if viewer is not None:
        pks = [viewer.pk]
        if viewer.partner_id is not None:
            pks.append(viewer.partner_id)
        my_rooms = list(
            app.models.Tournament.objects.incompletes()
            .filter(is_private=True, tournamentsignup__player_id__in=pks)
            .distinct()
            .order_by("-display_number")
        )

    hands_in_progress = []
    for hand in (
        app.models.Hand.objects.filter(is_complete=False)
        .select_related("board__tournament")
        .order_by("-last_action_time")[:12]
    ):
        access = app.visibility.hand_access(hand=hand, viewer=viewer)
        if access.mode is app.visibility.HandViewMode.forbidden:
            continue
        hands_in_progress.append(hand)

    context = {
        "open_tournaments": open_tournaments,
        "my_rooms": my_rooms,
        "hands_in_progress": hands_in_progress,
        "has_player": viewer is not None,
    }
    return TemplateResponse(request=request, template="lobby.html", context=context)


# TODO -- I don't think anyone listens for these
@logged_in_as_player_required(redirect=False)
def send_lobby_message(request):
    if request.method == "POST":
        # Creating the message is enough; the app_message trigger drives the
        # broadcast (see docs/README.listen-notify.md).
        Message.create_lobby_message(
            from_player=Player.objects.get_from_user(request.user),
            message=json.loads(request.body)["message"],
        )
    return HttpResponse()
