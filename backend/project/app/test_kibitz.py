"""观战延迟：旁观者看到的是 N 秒之前的牌局。"""

from __future__ import annotations

import datetime

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client
from django.urls import reverse
from django.utils import timezone

import app.kibitz
import app.models
from app.models import Call, Hand, Player
from app.rules import Bid
from app.testutils import set_auction_to


def _spectator(name: str = "kibitzer") -> Player:
    user = auth_models.User.objects.create_user(name)
    return Player.objects.create(user=user)


def _set_delay(hand: Hand, seconds: int) -> None:
    tournament = hand.board.tournament
    tournament.kibitz_delay_seconds = seconds
    tournament.save(update_fields=["kibitz_delay_seconds"])


def _hand_with_four_calls(usual_setup: Hand) -> Hand:
    return set_auction_to(Bid.deserialize("1N"), usual_setup)


@pytest.mark.django_db
def test_a_spectator_sees_nothing_written_inside_the_delay(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)
    spectator = _spectator()

    fresh = Hand.objects.get(pk=hand.pk)
    app.kibitz.apply(hand=fresh, viewer=spectator)
    assert len(fresh.get_xscript().auction.player_calls) == 0

    # The live transcript is untouched: a player at the table sees all four calls.
    live = Hand.objects.get(pk=hand.pk)
    assert len(live.get_xscript().auction.player_calls) == 4


@pytest.mark.django_db
def test_a_spectator_still_sees_records_older_than_the_delay(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)
    old = timezone.now() - datetime.timedelta(seconds=90)
    first_two = list(Call.objects.filter(hand=hand).order_by("id")[:2])
    Call.objects.filter(pk__in=[call.pk for call in first_two]).update(created=old)

    fresh = Hand.objects.get(pk=hand.pk)
    app.kibitz.apply(hand=fresh, viewer=_spectator())
    assert len(fresh.get_xscript().auction.player_calls) == 2


@pytest.mark.django_db
def test_the_director_and_the_players_are_never_delayed(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)

    north = Player.objects.get(pk=hand.North.pk)
    assert len(Hand.objects.get(pk=hand.pk).get_xscript().auction.player_calls) == 4

    director = _spectator("director")
    director.is_director = True
    director.save()
    fresh = Hand.objects.get(pk=hand.pk)
    app.kibitz.apply(hand=fresh, viewer=director)
    assert len(fresh.get_xscript().auction.player_calls) == 4

    assert north.pk in hand.player_pks()


@pytest.mark.django_db
def test_zero_delay_means_live(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 0)

    fresh = Hand.objects.get(pk=hand.pk)
    app.kibitz.apply(hand=fresh, viewer=_spectator())
    assert len(fresh.get_xscript().auction.player_calls) == 4


@pytest.mark.django_db
def test_a_finished_hand_is_never_delayed(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)
    hand.is_complete = True
    hand.save(update_fields=["is_complete"])

    fresh = Hand.objects.get(pk=hand.pk)
    app.kibitz.apply(hand=fresh, viewer=_spectator())
    assert len(fresh.get_xscript().auction.player_calls) == 4


@pytest.mark.django_db
def test_the_pbn_export_respects_the_delay(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)

    spectator = _spectator()
    c = Client()
    c.force_login(spectator.user)
    response = c.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))

    assert response.status_code == 200
    assert '[Contract "1N"]' not in response.content.decode()

    player = Client()
    player.force_login(hand.North.user)
    live = player.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert live.status_code == 403, "a player may not export the whole deal mid-play"

    # Staff have no Player and can watch any hand; they still get the live deal.
    staff = auth_models.User.objects.create_user("pbn-staff", is_staff=True)
    c.force_login(staff)
    live = c.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert live.status_code == 200
    assert '[Contract "1N"]' in live.content.decode()


@pytest.mark.django_db
def test_a_director_sets_the_delay_from_the_dashboard(usual_setup: Hand) -> None:
    hand = usual_setup
    tournament = hand.board.tournament
    director = _spectator("the-director")
    director.is_director = True
    director.save()

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-kibitz-delay", kwargs={"pk": tournament.pk}),
        {"kibitz_delay_seconds": "45"},
    )
    assert response.status_code == 302

    tournament.refresh_from_db()
    assert tournament.kibitz_delay_seconds == 45
    assert app.models.DirectorAction.objects.filter(
        actor=director, kind=app.models.DirectorAction.KIND_KIBITZ_DELAY
    ).exists()


@pytest.mark.django_db
def test_a_nonsense_delay_is_refused(usual_setup: Hand) -> None:
    hand = usual_setup
    tournament = hand.board.tournament
    director = _spectator("the-director")
    director.is_director = True
    director.save()

    c = Client()
    c.force_login(director.user)
    before = tournament.kibitz_delay_seconds
    for bad in ("-5", "9999", "abc"):
        c.post(
            reverse("app:director-kibitz-delay", kwargs={"pk": tournament.pk}),
            {"kibitz_delay_seconds": bad},
        )
        tournament.refresh_from_db()
        assert tournament.kibitz_delay_seconds == before, bad


@pytest.mark.django_db
def test_a_spectator_can_still_open_the_page(usual_setup: Hand) -> None:
    hand = _hand_with_four_calls(usual_setup)
    _set_delay(hand, 30)

    c = Client()
    c.force_login(_spectator().user)
    response = c.get(reverse("app:hand-dispatch", kwargs={"pk": hand.pk}))

    assert response.status_code == 200
