"""管理台：管理员只需要干一件事 —— 发/收「裁判」权限。

两个概念刻意分开：

* **管理员** 是账号层面的：`User.is_staff`。能进这个页面，但也只干这一件事。
* **裁判** 是比赛里的：`Player.is_director`。能暂停比赛、改分、看四家牌、改座位。

所以这个页面只剩两份名单：普通用户和裁判，各自一条「变过去 / 变回来」的按钮。
别的管理操作（建账号、改密码、踢人、清理）请用 Django 后台 `/admin/`。
"""

from __future__ import annotations

import functools
import logging
from typing import Any

import django.contrib.messages as django_web_messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.views.decorators.http import require_http_methods

import app.models
import app.permissions
from app.models import Player
from app.views import Forbid

logger = logging.getLogger(__name__)


def admin_required(view_function):
    """Only a staff account may proceed. Directors deliberately do not qualify."""

    @functools.wraps(view_function)
    def wrapper(request: HttpRequest, *args, **kwargs):
        if not app.permissions.is_admin(request.user):
            return Forbid("这是管理员的管理台，裁判请用比赛页里的「裁判台」。")
        return view_function(request, *args, **kwargs)

    return wrapper


def _people(*, is_director: bool) -> list[dict[str, Any]]:
    """The list of real players who are (or are not) directors, by username."""
    players = (
        Player.objects.filter(synthetic=False, is_director=is_director)
        .select_related("user")
        .order_by("user__username")
    )
    return [{"pk": player.pk, "name": player.name} for player in players]


@admin_required
def console_view(request: HttpRequest) -> TemplateResponse:
    return TemplateResponse(
        request,
        "admin_console.html",
        context={
            "directors": _people(is_director=True),
            "users": _people(is_director=False),
        },
    )


@require_http_methods(["POST"])
@admin_required
def console_toggle_director_view(request: HttpRequest, pk: int) -> HttpResponse:
    """把普通用户变成裁判，或者把裁判变回普通用户。

    裁判不参赛：升为裁判时，把他的报名撤掉（搭档的也撤，一对拆开没法打），
    房间里占的座位也放掉。正在牌桌上的人不能升 —— 那一副会没法算。
    """
    player: Player = get_object_or_404(Player, pk=pk)

    if player.synthetic:
        django_web_messages.error(request, "机器人不能当裁判。")
        return redirect("app:console")

    if not player.is_director:
        if player.current_hand_id is not None:
            django_web_messages.error(
                request, f"{player.name} 正在牌桌上，先打完或离桌再设为裁判。"
            )
            return redirect("app:console")

        pair = [player] + ([player.partner] if player.partner is not None else [])
        signups = app.models.TournamentSignup.objects.filter(player__in=pair)
        affected_tournament_pks = set(signups.values_list("tournament_id", flat=True))
        dropped, _ = signups.delete()
        # The pair list of every event those signups named just changed.
        for old_tournament in app.models.Tournament.objects.filter(
            pk__in=affected_tournament_pks
        ):
            old_tournament.invalidate_movement_cache()
        # A director does not play, so neither half of the pair may keep a room seat:
        # leaving the partner's seat behind would wedge that room at three people.
        app.models.RoomSeat.objects.filter(player__in=pair).update(player=None)

        player.is_director = True
        player.save(update_fields=["is_director"])
        logger.info(
            "admin %s 把 %s 设为裁判（撤掉 %s 条报名）", request.user, player.name, dropped
        )
        message = f"已把 {player.name} 设为裁判。"
        if dropped:
            message += f" TA 的报名已撤销（{dropped} 条）。"
        django_web_messages.success(request, message)
        return redirect("app:console")

    player.is_director = False
    player.save(update_fields=["is_director"])
    logger.info("admin %s 把 %s 变回普通用户", request.user, player.name)
    django_web_messages.warning(
        request, f"已把 {player.name} 变回普通用户，TA 现在可以报名比赛了。"
    )
    return redirect("app:console")
