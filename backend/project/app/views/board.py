from __future__ import annotations

import django.contrib.messages as django_web_messages
from django.conf import settings
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import reverse

import app.models
import app.readers
from app.models.types import PK


def board_archive_view(request: HttpRequest, pk: PK) -> HttpResponse:
    board: app.models.Board = get_object_or_404(app.models.Board, pk=pk)
    # TODO -- this is too strict, and it is the last card-visibility check that doesn't
    # go through app/visibility.py.  `card_visibility_level` already gets the case this
    # gets wrong right: an anonymous visitor may see a completed tournament.
    if not request.user.is_authenticated and not board.tournament.is_complete:
        return HttpResponseRedirect(settings.LOGIN_URL + f"?next={request.path}")

    as_viewed_by: app.models.Player | None = None

    if request.user.is_authenticated:
        as_viewed_by = getattr(request.user, "player", None)

    annotated_hands = app.readers.get_board_archive_hands(board=board, as_viewed_by=as_viewed_by)

    return TemplateResponse(
        request=request,
        template="board_archive.html",
        context={
            "annotated_hands": annotated_hands,
            "board": board,
            "viewer_played_this_board": any(h.dis_my_hand for h in annotated_hands),
        },
    )


def _may_manage_boards(request: HttpRequest) -> bool:
    """Admins (staff) and directors (Player.is_director) may manage the board pool."""
    if getattr(request.user, "is_staff", False):
        return True
    player = getattr(request.user, "player", None)
    return player is not None and player.is_director


def board_manage_view(request: HttpRequest) -> HttpResponse:
    """牌副管理：裁判或管理员生成、查看、删除比赛用的预发牌。"""
    if not _may_manage_boards(request):
        return HttpResponseForbidden("只有裁判或管理员可以管理牌副。")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "generate":
            try:
                count = int(request.POST.get("count") or 0)
            except ValueError:
                count = 0
            if not 1 <= count <= 100:
                django_web_messages.error(request, "生成副数要在 1 到 100 之间。")
            else:
                made = app.models.PreDealtBoard.objects.generate(count)
                django_web_messages.success(request, f"已生成 {len(made)} 副牌。")
        elif action == "delete":
            board = get_object_or_404(
                app.models.PreDealtBoard, pk=request.POST.get("pk") or 0
            )
            number = board.number
            board.delete()
            app.models.PreDealtBoard.objects.renumber()
            django_web_messages.success(request, f"第 {number} 副已删除，其余牌副已重新编号。")
        else:
            django_web_messages.error(request, "不认识这个操作。")
        return HttpResponseRedirect(reverse("app:board-list"))

    return TemplateResponse(
        request=request,
        template="board_list.html",
        context={"boards": app.models.PreDealtBoard.objects.all()},
    )
