"""Nobody should ever be stuck "seated" at a table they walked away from.

The bug these pin down: `Player.currently_seated` is `current_hand is not None`, and
nothing clears that pointer when a browser tab closes.  A half-played hand therefore
held four seats forever, and `sign_up_player_and_partner` refused every later signup
with "at least one of you is currently seated" -- for a table nobody was sitting at.
"""

import datetime

import pytest
from django.utils import timezone

import app.models
from app.models.hand import STALE_HAND_AFTER
from app.models.tournament import (
    PlayerNotSeatedError,
    TournamentSignupError,
    abandon_stale_hands,
)
from app.testutils import create_a_tournament

STALE_MINUTES = STALE_HAND_AFTER.seconds // 60 + 1


def _idle(hand: app.models.Hand, *, minutes: int = STALE_MINUTES) -> app.models.Hand:
    """Push the hand's last activity into the past without touching the cards."""
    hand.last_action_time = timezone.now() - datetime.timedelta(minutes=minutes)
    hand.save(update_fields=["last_action_time"])
    return hand


@pytest.mark.django_db
def test_a_hand_nobody_touched_is_stale() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    assert not hand.is_stale, "a hand dealt seconds ago must not look dead"

    _idle(hand)
    assert hand.is_stale


@pytest.mark.django_db
def test_a_paused_tournament_keeps_its_hands_even_when_idle() -> None:
    """Pausing is "freeze play", not "abandon everything after 30 minutes"."""
    tournament = create_a_tournament(
        stage="playing", num_pairs=2, boards_per_round_per_table=1
    )
    hand = tournament.hands().first()
    assert hand is not None
    _idle(hand)

    tournament.pause()

    assert abandon_stale_hands() == 0
    hand.refresh_from_db()
    assert not hand.is_abandoned


@pytest.mark.django_db
def test_a_finished_hand_is_never_stale() -> None:
    tournament = create_a_tournament(stage="complete", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().filter(is_complete=True).first()
    assert hand is not None

    _idle(hand)
    assert not hand.is_stale, "a played-out hand keeps its score; it is not stale"


@pytest.mark.django_db
def test_the_sweep_frees_the_seats_of_a_dead_hand() -> None:
    """The clock's sweep is what saves a player who simply closed the tab."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    assert app.models.Player.objects.filter(current_hand=hand).count() == 4

    _idle(hand)
    abandoned = abandon_stale_hands()

    assert abandoned == 1
    hand.refresh_from_db()
    assert hand.is_abandoned
    assert not app.models.Player.objects.filter(current_hand=hand).exists(), "seats still held"


@pytest.mark.django_db
def test_the_sweep_leaves_a_live_hand_alone() -> None:
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    assert abandon_stale_hands() == 0

    hand.refresh_from_db()
    assert not hand.is_abandoned
    assert app.models.Player.objects.filter(current_hand=hand).count() == 4


@pytest.mark.django_db
def test_signing_up_heals_a_stale_seat_instead_of_refusing() -> None:
    """The 403 the user reported: a dead hand blocked a signup that had nothing to do with it."""
    stuck = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    dead_hand = stuck.hands().first()
    assert dead_hand is not None
    _idle(dead_hand)

    player = dead_hand.North
    player.refresh_from_db()
    assert player.currently_seated

    fresh = create_a_tournament(stage="open", num_pairs=2, boards_per_round_per_table=1)
    fresh.sign_up_player_and_partner(player)

    assert app.models.TournamentSignup.objects.filter(
        tournament=fresh, player__in={player, player.partner}
    ).count() == 2


@pytest.mark.django_db
def test_signing_up_still_refuses_a_hand_that_is_really_being_played() -> None:
    live = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = live.hands().first()
    assert hand is not None

    player = hand.North
    fresh = create_a_tournament(stage="open", num_pairs=2, boards_per_round_per_table=1)

    with pytest.raises(PlayerNotSeatedError) as caught:
        fresh.sign_up_player_and_partner(player)

    assert "还在第" in str(caught.value), "the message should be Chinese, not a raw exception"
    assert "currently seated" not in str(caught.value)


@pytest.mark.django_db
def test_a_player_without_a_partner_gets_a_chinese_message() -> None:
    lonely = app.models.Player.objects.create_synthetic()
    lonely.partner = None
    lonely.save()

    tournament = create_a_tournament(stage="open", num_pairs=2, boards_per_round_per_table=1)
    with pytest.raises(TournamentSignupError) as caught:
        tournament.sign_up_player_and_partner(lonely)

    assert "还没有搭档" in str(caught.value)
