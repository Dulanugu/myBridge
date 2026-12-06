"""Practice-table lifecycle: redeal, difficulty, and the human staying declarer."""

from __future__ import annotations

import datetime

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import app.practice
from app.models import Player
from app.models.hand import STALE_HAND_AFTER
from app.rules import Bid, Suit


def _human_player(name: str = "practicer") -> Player:
    user = auth_models.User.objects.create_user(name)
    return Player.objects.create(user=user)


@pytest.mark.django_db
def test_practice_hands_can_be_dealt_ten_times_in_a_row() -> None:
    player = _human_player()
    hands = []

    for _ in range(10):
        hand = app.practice.create_practice_hand(player)
        hands.append(hand)
        player.refresh_from_db()
        assert player.current_hand == hand
        assert all(getattr(hand, direction) is not None for direction in ("North", "East", "South", "West"))

    for old in hands[:-1]:
        old.refresh_from_db()
        assert old.is_abandoned or old.is_complete, f"{old} was neither abandoned nor completed"

    latest = hands[-1]
    assert not latest.is_complete
    assert not latest.is_abandoned


@pytest.mark.django_db
def test_the_human_is_declarer_after_the_practice_bots_pass() -> None:
    player = _human_player()
    hand = app.practice.create_practice_hand(player)

    assert hand.player_who_may_call == player
    hand.add_call(call=Bid(level=1, denomination=Suit.CLUBS), player=player)
    app.practice.advance_bots(hand)

    assert hand.auction.found_contract
    assert hand.model_declarer == player


@pytest.mark.django_db
def test_practice_difficulty_is_stored_and_normal_play_runs() -> None:
    player = _human_player()
    hand = app.practice.create_practice_hand(player, difficulty="normal")
    assert hand.board.tournament.practice_difficulty == "normal"

    hand.add_call(call=Bid(level=1, denomination=Suit.CLUBS), player=player)
    app.practice.advance_bots(hand)

    # West leads. The next seat is dummy, which the human declarer controls, so the
    # bot loop stops there.
    assert hand.play_set.count() == 1
    seat = hand.next_seat_to_play
    assert seat is not None
    assert hand.player_who_controls_seat(seat, right_this_second=True) == player

    xscript = hand.get_xscript()
    dummy_cards = xscript.dealt_cards_by_seat[seat]
    assert dummy_cards is not None
    legal = xscript.legal_cards(some_cards=list(dummy_cards))
    hand.add_play_from_model_player(player=player, card=legal[0])
    app.practice.advance_bots(hand)

    # East follows, then it is declarer South's turn again.
    assert hand.play_set.count() == 3


@pytest.mark.django_db
def test_practice_view_accepts_a_difficulty_parameter() -> None:
    player = _human_player()
    client = Client()
    client.force_login(player.user)

    response = client.get(reverse("app:practice"), {"difficulty": "normal"})
    assert response.status_code == 302

    player.refresh_from_db()
    assert player.current_hand is not None
    assert player.current_hand.board.tournament.practice_difficulty == "normal"

@pytest.mark.django_db
def test_a_practice_hand_abandoned_by_closing_the_tab_releases_the_bots() -> None:
    """The reported "电脑用户无法释放": three bots sat at an unfinished practice hand.

    Nothing ever touches a practice hand again once its human closes the browser, so
    before this the three bots stayed seated forever and the next deal either reused
    them (wrongly) or ran out of names.
    """
    player = _human_player("abandoner")
    hand = app.practice.create_practice_hand(player)

    seats = ["North", "East", "South", "West"]
    bots = [getattr(hand, direction) for direction in seats if getattr(hand, direction) != player]
    assert len(bots) == 3

    # No clicks, no abandon: just an old last_action_time, as if the tab vanished.
    hand.last_action_time = timezone.now() - STALE_HAND_AFTER - datetime.timedelta(minutes=1)
    hand.save(update_fields=["last_action_time"])

    app.practice.create_practice_hand(player)

    hand.refresh_from_db()
    assert hand.is_abandoned, "the silent practice hand should be marked over"
    assert not Player.objects.filter(current_hand=hand).exists(), "bots are still seated"
