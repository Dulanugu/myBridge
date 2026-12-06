"""管理台：只有管理员（Django `is_staff`）能进，管人和机器人。

这里刻意和"裁判"分开：

* **管理员** 是账号层面的：`User.is_staff`。能进这个页面，管选手、管机器人、给
  别人（或自己）发裁判权限。
* **裁判** 是比赛里的：`Player.is_director`。能暂停比赛、改分、看四家牌、改座位。

所以管理员默认**不是**裁判 —— 想当裁判就在这个页面给自己勾一下；反过来，一个裁判
进不了这个页面。这条分界就是用户要求的"两个概念分开"。
"""

from __future__ import annotations

import datetime
import functools
import logging
from typing import Any

import django.contrib.messages as django_web_messages
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

import app.models
from app.models import Player
from app.views import Forbid

logger = logging.getLogger(__name__)

# 一个机器人最后活动超过这么久、又没有搭档也不在打牌，就当它是从池子里漏出来的，
# 可以回收。和 `Hand.is_stale` 的 30 分钟不是一个概念：那说的是"这桌没人了"，这里
# 说的是"这个机器人没人用"。
IDLE_ROBOT_AFTER_HOURS = 1


def admin_required(view_function):
    """Only a staff account may proceed. Directors deliberately do not qualify."""

    @functools.wraps(view_function)
    def wrapper(request: HttpRequest, *args, **kwargs):
        if not getattr(request.user, "is_staff", False):
            return Forbid("这是管理员的管理台，裁判请用比赛页里的「裁判台」。")
        return view_function(request, *args, **kwargs)

    return wrapper


def _is_idle_robot(player: Player, *, has_played_hands: bool | None = None) -> bool:
    """A synthetic player nobody is using, that never played a hand, and that is old
    enough to be from an earlier session rather than one being set up right now.

    `Hand.North/East/South/West` cascade on delete, so a robot that appears in a hand
    must never be deleted: that would take the hand (and its score) with it.

    Pass `has_played_hands` when the caller already knows it (the page annotates it),
    otherwise it costs a query per player.
    """
    if not player.synthetic:
        return False
    if player.partner_id is not None or player.current_hand_id is not None:
        return False
    if player.created > timezone.now() - datetime.timedelta(hours=IDLE_ROBOT_AFTER_HOURS):
        return False
    if has_played_hands is None:
        has_played_hands = player.hands_played.exists()
    return not has_played_hands


def _player_rows(*, q: str, synthetic: bool) -> list[dict[str, Any]]:
    from django.db.models import Exists, OuterRef

    from app.models import Hand

    ever_played_a_hand = Hand.objects.filter(Hand.has_player(OuterRef("pk")))

    players = (
        Player.objects.filter(synthetic=synthetic)
        .select_related("user", "partner", "current_hand", "current_hand__board")
        .annotate(has_played_hands=Exists(ever_played_a_hand))
        .order_by("user__username")
    )
    if q:
        players = players.filter(
            Q(user__username__icontains=q) | Q(partner__user__username__icontains=q)
        )

    rows = []
    for player in players[:200]:
        hand = player.current_hand
        rows.append(
            {
                "pk": player.pk,
                "name": player.name,
                "partner": player.partner,
                "hand": hand,
                "is_director": player.is_director,
                "is_admin": player.user.is_staff,
                "is_idle_robot": _is_idle_robot(
                    player, has_played_hands=player.has_played_hands  # type: ignore[attr-defined]
                ),
                "last_action": player.last_action,
            }
        )
    return rows


@admin_required
def console_view(request: HttpRequest) -> TemplateResponse:
    from app.models import DirectorAction, Hand, Tournament

    q = (request.GET.get("q") or "").strip()

    players = _player_rows(q=q, synthetic=False)
    robots = _player_rows(q=q, synthetic=True)

    real_players = Player.objects.filter(synthetic=False)
    context = {
        "q": q,
        "players": players,
        "robots": robots,
        "counts": {
            "players": real_players.count(),
            "directors": real_players.filter(is_director=True).count(),
            "admins": real_players.filter(user__is_staff=True).count(),
            "robots": Player.objects.filter(synthetic=True).count(),
            "idle_robots": sum(1 for row in robots if row["is_idle_robot"]),
            "seated": real_players.filter(current_hand__isnull=False).count(),
            "live_hands": Hand.objects.filter(
                is_complete=False, abandoned_because__isnull=True
            ).count(),
            "live_tournaments": Tournament.objects.incompletes().count(),
        },
        "recent_actions": DirectorAction.objects.select_related(
            "tournament", "hand", "actor__user"
        ).order_by("-created_at")[:30],
        "idle_robot_after_hours": IDLE_ROBOT_AFTER_HOURS,
    }
    return TemplateResponse(request, "admin_console.html", context=context)


@require_http_methods(["POST"])
@admin_required
def console_toggle_director_view(request: HttpRequest, pk: int) -> HttpResponse:
    """给选手发裁判权限 / 收回。"""
    player: Player = get_object_or_404(Player, pk=pk)

    if player.synthetic:
        django_web_messages.error(request, "机器人不能当裁判。")
        return redirect("app:console")

    player.is_director = not player.is_director
    player.save(update_fields=["is_director"])
    logger.info(
        "admin %s 把 %s 的裁判权限改成 %s",
        request.user,
        player.name,
        player.is_director,
    )
    if player.is_director:
        django_web_messages.success(request, f"已把 {player.name} 设为裁判。")
    else:
        django_web_messages.warning(request, f"已收回 {player.name} 的裁判权限。")
    return redirect("app:console")


@require_http_methods(["POST"])
@admin_required
def console_unseat_view(request: HttpRequest, pk: int) -> HttpResponse:
    """强制离桌：和「长时间无人出牌」走同一条路，赛程的记录方式保持一致。"""
    player: Player = get_object_or_404(Player, pk=pk)

    if player.current_hand is None:
        django_web_messages.info(request, f"{player.name} 本来就不在牌桌上。")
        return redirect("app:console")

    hand = player.current_hand
    is_practice = hand.board.group == app.models.common.PRACTICE_BOARD_GROUP
    player.abandon_my_hand(
        reason="管理员强制离桌",
        advance_round=not is_practice,
    )
    logger.info("admin %s 把 %s 从 %s 上请了下来", request.user, player.name, hand)
    django_web_messages.warning(
        request, f"已把 {player.name} 请下牌桌；这一副作废，搭档也一起离桌。"
    )
    return redirect("app:console")


@require_http_methods(["POST"])
@admin_required
def console_split_view(request: HttpRequest, pk: int) -> HttpResponse:
    """拆伙：选手和搭档分开，报名一起作废。"""
    player: Player = get_object_or_404(Player, pk=pk)

    if player.partner is None:
        django_web_messages.info(request, f"{player.name} 没有搭档。")
        return redirect("app:console")

    partner_name = player.partner.name
    try:
        player.break_partnership()
    except app.models.PartnerException as e:
        django_web_messages.error(request, str(e))
        return redirect("app:console")

    logger.info("admin %s 拆了 %s 和 %s", request.user, player.name, partner_name)
    django_web_messages.warning(request, f"已让 {player.name} 和 {partner_name} 拆伙。")
    return redirect("app:console")


@require_http_methods(["POST"])
@admin_required
def console_retire_robot_view(request: HttpRequest, pk: int) -> HttpResponse:
    """回收一个没人用的机器人。

    `Hand` 的四个座位外键是 CASCADE 的，删掉一个打过牌的机器人会把那些牌局（以及
    成绩）一起带走，所以这里只回收"从来没用过、现在也没人占着"的。
    """
    player: Player = get_object_or_404(Player, pk=pk)

    if not _is_idle_robot(player):
        django_web_messages.error(
            request,
            f"{player.name} 现在不能回收：它要么有搭档、要么正在打牌、要么打过牌。",
        )
        return redirect("app:console")

    name = player.name
    player.user.delete()  # 一对一到 Player，删账号会把机器人一起删掉
    logger.info("admin %s 回收了机器人 %s", request.user, name)
    django_web_messages.success(request, f"已回收机器人 {name}。")
    return redirect("app:console")


@require_http_methods(["POST"])
@admin_required
def console_retire_idle_robots_view(request: HttpRequest) -> HttpResponse:
    """把池子里漏出来的机器人一次清干净。"""
    retired = 0
    for player in Player.objects.filter(
        synthetic=True,
        partner__isnull=True,
        current_hand__isnull=True,
        created__lt=timezone.now() - datetime.timedelta(hours=IDLE_ROBOT_AFTER_HOURS),
    ).select_related("user"):
        if not _is_idle_robot(player):
            continue
        name = player.name
        player.user.delete()
        logger.info("admin %s 批量回收机器人 %s", request.user, name)
        retired += 1

    if retired:
        django_web_messages.success(request, f"回收了 {retired} 个空闲机器人。")
    else:
        django_web_messages.info(request, "没有可以回收的机器人。")
    return redirect("app:console")
