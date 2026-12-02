"""Timeout hosting: an absent human's seat is played by the bot."""

from __future__ import annotations

import datetime

import pytest
from django.http import HttpResponse
from django.test import RequestFactory
from django.utils import timezone

import app.presence
from app.management.commands.ai_bot import Command, get_next_hand
from app.models import Hand, Player


def _make_hand_timed_out(hand: Hand, *, seconds: int = 11) -> Player:
    tournament = hand.board.tournament
    tournament.auto_play_after_seconds = 10
    tournament.tempo_seconds = 0
    tournament.save()

    for direction in ("North", "East", "South", "West"):
        player = getattr(hand, direction)
        player.allow_bot_to_play_for_me = False
        player.save()
        app.presence.mark_offline(player.pk)

    hand.last_action_time = timezone.now() - datetime.timedelta(seconds=seconds)
    hand.save(update_fields=["last_action_time"])

    current = hand.player_who_may_call or hand.player_who_may_play
    assert current is not None
    return current


@pytest.mark.django_db
def test_presence_round_trip() -> None:
    app.presence.mark_offline(1)
    assert not app.presence.is_online(1)

    app.presence.mark_online(1)
    assert app.presence.is_online(1)

    app.presence.mark_offline(1)
    assert not app.presence.is_online(1)


@pytest.mark.django_db
def test_presence_middleware_marks_the_requesting_player_online(usual_setup: Hand) -> None:
    player = usual_setup.North
    app.presence.mark_offline(player.pk)

    request = RequestFactory().get("/")
    request.user = player.user

    middleware = app.presence.PresenceMiddleware(lambda _request: HttpResponse())
    middleware(request)

    assert app.presence.is_online(player.pk)


@pytest.mark.django_db
def test_an_offline_human_is_auto_played_after_the_timeout(usual_setup: Hand) -> None:
    hand = usual_setup
    current = _make_hand_timed_out(hand)
    assert not app.presence.is_online(current.pk)

    before = hand.call_set.count() + hand.play_set.count()
    assert get_next_hand() == hand

    command = Command()
    assert command.process_one("http://unused", {}, ai_client=None) is True

    hand.refresh_from_db()
    assert hand.call_set.count() + hand.play_set.count() == before + 1
    assert hand.last_action_time > timezone.now() - datetime.timedelta(seconds=5)


@pytest.mark.django_db
def test_a_connected_human_is_never_auto_played(usual_setup: Hand) -> None:
    hand = usual_setup
    current = _make_hand_timed_out(hand)
    app.presence.mark_online(current.pk)

    assert get_next_hand() is None


@pytest.mark.django_db
def test_a_human_who_has_not_timed_out_is_not_auto_played(usual_setup: Hand) -> None:
    hand = usual_setup
    current = _make_hand_timed_out(hand, seconds=1)
    assert not app.presence.is_online(current.pk)

    assert get_next_hand() is None


@pytest.mark.django_db
def test_zero_disables_auto_play(usual_setup: Hand) -> None:
    hand = usual_setup
    current = _make_hand_timed_out(hand)
    tournament = hand.board.tournament
    tournament.auto_play_after_seconds = 0
    tournament.save()

    assert not app.presence.is_online(current.pk)
    assert get_next_hand() is None
