"""声称：庄家提出墩数，防守方确认后直接结算。"""

from __future__ import annotations

import pytest
from django.test import Client
from django.urls import reverse

import app.models
from app.models import Hand, Player
from app.rules import Bid
from app.testutils import set_auction_to


def _hand_in_progress(usual_setup: Hand) -> Hand:
    return set_auction_to(Bid.deserialize("1N"), usual_setup)


def _client_for(player: Player) -> Client:
    c = Client()
    c.force_login(player.user)
    return c


def _defender(hand: Hand) -> Player:
    return next(
        p
        for p in hand.players()
        if p.pk not in (hand.model_declarer.pk, hand.model_dummy.pk)
    )


@pytest.mark.django_db
def test_the_declarer_claims_and_a_defender_accepts(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)
    declarer = hand.North
    defender = _defender(hand)

    hand.claim(player=declarer, tricks=9)
    assert hand.has_pending_claim
    assert not hand.is_complete

    hand.accept_claim(player=defender)
    assert hand.is_claimed
    assert hand.is_complete
    assert hand.claimed_tricks == 9

    score = hand.final_score()
    assert score is not None
    assert score != 0
    assert (score.north_south_points, score.east_west_points) != (0, 0)


@pytest.mark.django_db
def test_a_defender_can_refuse_and_play_continues(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)

    hand.claim(player=hand.North, tricks=7)
    hand.reject_claim(player=_defender(hand))

    assert not hand.has_pending_claim
    assert not hand.is_complete
    assert hand.claimed_tricks is None


@pytest.mark.django_db
def test_only_the_declarer_may_claim(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)

    with pytest.raises(app.models.HandError):
        hand.claim(player=_defender(hand), tricks=7)


@pytest.mark.django_db
def test_the_declarer_cannot_accept_their_own_claim(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)
    hand.claim(player=hand.North, tricks=7)

    with pytest.raises(app.models.HandError):
        hand.accept_claim(player=hand.North)


@pytest.mark.django_db
def test_the_claim_endpoints_work_over_http(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)
    declarer = hand.North
    defender = _defender(hand)

    response = _client_for(declarer).post(
        reverse("app:hand-claim", kwargs={"pk": hand.pk}), {"tricks": "10"}
    )
    assert response.status_code == 302

    hand.refresh_from_db()
    assert hand.claimed_tricks == 10

    response = _client_for(defender).post(
        reverse("app:hand-claim-respond", kwargs={"pk": hand.pk}), {"action": "accept"}
    )
    assert response.status_code == 302

    hand.refresh_from_db()
    assert hand.is_complete
    assert hand.is_claimed


@pytest.mark.django_db
def test_a_claimed_hand_scores_in_the_tournament(usual_setup: Hand) -> None:
    hand = _hand_in_progress(usual_setup)
    tournament = hand.board.tournament

    hand.claim(player=hand.North, tricks=13)
    hand.accept_claim(player=_defender(hand))

    scored = tournament.matchpoints_by_pair()
    assert scored
    assert any(pair[0].pk == hand.North.pk or pair[1].pk == hand.North.pk for pair in scored)
