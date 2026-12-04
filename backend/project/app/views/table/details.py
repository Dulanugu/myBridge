from __future__ import annotations

import logging

from django import forms
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.utils.html import format_html
from django.views.decorators.http import require_http_methods

import app.models
import app.practice
import app.zh
from app import rules
from app.views import Forbid
from app.views.misc import (
    AuthedHttpRequest,
    logged_in_as_player_required,
)

logger = logging.getLogger(__name__)


def _bots_follow(hand: app.models.Hand) -> None:
    """Let computer-controlled seats answer at once.

    Practice tables depend on this; the separate `ai_bot` poller would work too,
    but it adds a few seconds of lag and races with this code, so it is not run.

    A finished hand deals the next board, so in that case the seats that need to
    move belong to the new hand, not this one.
    """
    try:
        targets = [hand]
        if hand.is_complete or hand.is_abandoned:
            targets = list(
                app.models.Hand.objects.filter(
                    board__tournament_id=hand.board.tournament_id,
                    is_complete=False,
                    abandoned_because__isnull=True,
                )
            )
        for target in targets:
            app.practice.advance_bots(target)
    except Exception:  # pragma: no cover - never let a bot bug break the human's turn
        logger.exception("Bots failed to follow up on %s", hand)


def _auction_channel_for_table(table):
    return str(table.pk)


@require_http_methods(["POST"])
@logged_in_as_player_required()
def call_post_view(request: AuthedHttpRequest) -> HttpResponse:
    preferred_type = request.get_preferred_type(["text/html", "application/json"])  # type: ignore [attr-defined]
    assert preferred_type is not None

    def _forbid(message: str) -> HttpResponse:
        return Forbid(message, content_type=preferred_type)

    assert request.user.player is not None
    hand = request.user.player.current_hand

    if hand is None:
        msg = f"{request.user.player.name} 现在不在牌桌上"
        return _forbid(msg)

    who_may_call = hand.player_who_may_call
    if who_may_call is None:
        return _forbid("现在不该任何人叫牌。")

    if request.user.player != who_may_call:
        return _forbid(
            f"还没轮到 {request.user.player.name} 叫牌，现在该 {who_may_call.name} 叫牌。"
        )

    serialized_call: str = request.POST["call"]
    libCall = rules.Bid.deserialize(serialized_call)

    explanation = request.POST.get("explanation", "")
    if explanation:
        libCall = libCall.with_explanation(explanation)

    try:
        hand.add_call(call=libCall, player=request.user.player)
    except (
        app.models.hand.AuctionError,
        app.models.hand.HandError,
        rules.AuctionException,
    ) as e:
        return _forbid(app.zh.call_error(str(e)))

    _bots_follow(hand)
    return HttpResponse()


@require_http_methods(["POST"])
@logged_in_as_player_required()
def play_post_view(request: AuthedHttpRequest) -> HttpResponse:
    preferred_type = request.get_preferred_type(["text/html", "application/json"])  # type: ignore [attr-defined]
    assert preferred_type is not None

    def _forbid(message: str) -> HttpResponse:
        return Forbid(message, content_type=preferred_type)

    assert request.user.player is not None
    hand: app.models.Hand | None = request.user.player.current_hand

    if hand is None:
        msg = f"{request.user.player.name} 现在不在牌桌上"
        return _forbid(msg)

    try:
        card = rules.Card.deserialize(request.POST["card"])
    except Exception as e:
        return _forbid(f"无法识别这张牌：{e}")

    try:
        hand.add_play_from_model_player(player=request.user.player, card=card)
    except (app.models.hand.PlayError, rules.PlayError) as e:
        return _forbid(app.zh.play_error(str(e)))

    _bots_follow(hand)
    return HttpResponse("<body>whatchoo lookin' at</body>")


@logged_in_as_player_required()
def sekrit_test_forms_view(
    request: AuthedHttpRequest, player: app.models.Player | None = None
) -> HttpResponse:
    if player is None:
        user = getattr(request, "user", None)
        if user is None:
            return HttpResponse(
                """
        <body>
        Happy now, anonymous user?
        </body>
    """
            )

        player = getattr(user, "player", None)
        if player is None:
            return HttpResponse(
                format_html(
                    """
        <body>
        No player -- happy now, user named ({})?
        </body>
        """,
                    user.username,
                )
            )

    # Find some hand in progress.
    hand = player.current_hand
    if hand is None:
        return HttpResponse(
            format_html(
                """
    <body>
    No current hand -- happy now, bitch ({})?
    </body>
    """,
                player.name,
            )
        )

    class WozzitForm(forms.Form):
        card = forms.CharField()

    # TODO:
    # populate the form with legitimate calls or plays
    context = dict(hand=hand, form=WozzitForm())

    return TemplateResponse(request, "sekrit-wozzit-template.html", context=context)
