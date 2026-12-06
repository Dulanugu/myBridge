"""PBN 的下载与导入页面。"""

from __future__ import annotations

import logging

import django.contrib.messages as django_web_messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_http_methods

import app.kibitz
import app.models
import app.pbn
import app.visibility
from app.views import Forbid
from app.views.tournament import director_required

logger = logging.getLogger(__name__)


def _pbn_response(text: str, *, filename: str) -> HttpResponse:
    response = HttpResponse(text, content_type="text/plain; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def hand_pbn_view(request: HttpRequest, pk: int) -> HttpResponse:
    """下载一副牌的 PBN。和看牌用同一个可见性判断：看不见的牌不能导出。

    PBN 里带的是**整副发牌**，不是写信人自己那手。所以「能打开这张牌桌」还不够：
    参与者在牌没打完时能看自己的牌，但不能把四家牌一起下载走。只有已经能看到
    全部四家（比赛结束、裁判、管理员、或自己那副已打完）时才允许导出。
    """
    hand: app.models.Hand = get_object_or_404(app.models.Hand, pk=pk)
    viewer = getattr(request.user, "player", None)
    is_staff = bool(getattr(request.user, "is_staff", False))

    if not is_staff:
        access = app.visibility.hand_access(hand=hand, viewer=viewer)
        if access.mode is app.visibility.HandViewMode.forbidden:
            return Forbid(access.explanation)

        # Same kibitz delay as the pages, so exporting is not a way around it.
        app.kibitz.apply(hand=hand, viewer=viewer)

        if (
            app.visibility.card_visibility_level(board=hand.board, viewer=viewer)
            is not app.visibility.CardVisibility.everything
        ):
            return Forbid("这副牌还在进行中：四家牌打完（或由裁判/管理员导出）之前，不能下载 PBN。")

    return _pbn_response(app.pbn.pbn_for_hand(hand), filename=f"hand-{hand.pk}.pbn")


def tournament_pbn_view(request: HttpRequest, pk: int) -> HttpResponse:
    """导出一场比赛的全部牌局。

    比赛结束后谁都能下（那时谁都能看牌）；比赛进行中只有裁判能下。
    """
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    viewer = getattr(request.user, "player", None)

    if not tournament.is_complete and not (viewer is not None and viewer.is_director):
        return Forbid("比赛还没结束：只有裁判能导出全部牌局。")

    return _pbn_response(
        app.pbn.pbn_for_tournament(tournament),
        filename=f"tournament-{tournament.display_number}.pbn",
    )


@require_http_methods(["POST"])
@director_required
def import_pbn_view(request: HttpRequest, pk: int) -> HttpResponse:
    """裁判把一份 PBN 的发牌导进这场比赛，作为新的牌副。"""
    tournament: app.models.Tournament = get_object_or_404(app.models.Tournament, pk=pk)
    director = getattr(request.user, "player", None)

    text = request.POST.get("pbn_text") or ""
    if uploaded := request.FILES.get("pbn_file"):
        text = uploaded.read().decode("utf-8", errors="replace")

    group = (request.POST.get("group") or "P").strip().upper()[:1] or "P"

    try:
        boards = app.pbn.import_pbn_into_tournament(
            text=text, tournament=tournament, group=group
        )
    except app.pbn.PBNError as e:
        django_web_messages.error(request, f"导入失败：{e}")
        return redirect("app:director-dashboard", pk=tournament.pk)

    app.models.record_director_action(
        actor=director,
        kind=app.models.DirectorAction.KIND_IMPORT_PBN,
        tournament=tournament,
        detail=f"导入 {len(boards)} 副（分组 {group}）",
    )
    django_web_messages.success(
        request, f"导入了 {len(boards)} 副牌，编号 {boards[0].display_number}–{boards[-1].display_number}。"
    )
    return redirect("app:director-dashboard", pk=tournament.pk)
