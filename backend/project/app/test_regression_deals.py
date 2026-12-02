"""Deterministic regression deals.

Each board is dealt from `Board.get_or_create_from_display_number`, whose RNG is
seeded by the tournament, the board number and the secret key, so a given test
run sees the same 50 deals every time.  The point is not to assert a particular
contract: it is to catch a rules or scoring change that loses a card, stops
after twelve tricks, or makes the duplicate score disagree with the transcript.
"""

from __future__ import annotations

import pytest

import app.models
import app.models.common
from app.rules import Bid, Card, Pass, Seat, Suit

NUM_DEALS = 50


def _set_one_club_auction(hand: app.models.Hand) -> None:
    assert hand.player_who_may_call is not None
    hand.add_call(call=Bid(level=1, denomination=Suit.CLUBS))
    for _ in range(3):
        hand.add_call(call=Pass)


def _play_out_fast(hand: app.models.Hand) -> None:
    """Play every card without asking DDS for the best one.

    Regression deals only need legal actions and a score; `slightly_less_dumb_play`
    double-dummy-solves every card, which makes a 50-deal suite take minutes. The
    first legal card still exercises the same follower constraints and scoring.
    """
    while (seat := hand.next_seat_to_play) is not None:
        player = hand.player_who_controls_seat(seat, right_this_second=True)
        xscript = hand.get_xscript()
        mine = xscript.dealt_cards_by_seat[seat]
        assert mine is not None
        already_played = {p.card for p in xscript.plays() if p.seat == seat}
        legal = xscript.legal_cards(some_cards=[c for c in mine if c not in already_played])
        assert legal, f"{hand}: {seat} has no legal card"
        hand.add_play_from_model_player(player=player, card=legal[0])


def _four_players() -> list[app.models.Player]:
    return [app.models.Player.objects.create_synthetic() for _ in range(4)]


def _deal_hand(
    *,
    tournament: app.models.Tournament,
    display_number: int,
    players: list[app.models.Player],
    table_display_number: int = 1,
) -> app.models.Hand:
    board, _ = app.models.Board.objects.get_or_create_from_display_number(
        display_number=display_number,
        tournament=tournament,
        group=app.models.common.PRACTICE_BOARD_GROUP,
    )
    return app.models.Hand.objects.create(
        board=board,
        table_display_number=table_display_number,
        North=players[0],
        East=players[1],
        South=players[2],
        West=players[3],
    )


def _assert_board_has_52_distinct_cards(board: app.models.Board) -> None:
    all_cards = []
    for seat in Seat:
        cards = board.cards_for_seat(seat)
        assert len(cards) == 13, f"{board}: {seat} has {len(cards)} cards"
        all_cards.extend(cards)

    assert len(set(all_cards)) == 52, f"{board}: duplicate or missing cards"


def _assert_completed_hand_is_consistent(hand: app.models.Hand) -> None:
    assert hand.is_complete, f"{hand} did not complete"
    xscript = hand.get_xscript()

    assert len(xscript.tricks) == 13, f"{hand}: {len(xscript.tricks)} tricks"
    plays = [play for trick in xscript.tricks for play in trick.plays]
    assert len(plays) == 52, f"{hand}: {len(plays)} plays"
    assert hand.declarer is not None, f"{hand}: no declarer after a 1C auction"

    score = xscript.final_score()
    assert score != 0, f"{hand}: final score is still the passed-out sentinel"
    assert (score.north_south_points == 0) != (score.east_west_points == 0), (
        f"{hand}: exactly one side should have a positive duplicate score: {score}"
    )
    assert score.north_south_tricks + score.east_west_tricks == 13, (
        f"{hand}: trick totals do not add up: {score}"
    )


@pytest.mark.parametrize("deal_index", range(NUM_DEALS))
def test_one_deal_plays_out_consistently(db: None, deal_index: int) -> None:
    tournament = app.models.Tournament.objects.create(tempo_seconds=0)
    players = _four_players()
    hand = _deal_hand(tournament=tournament, display_number=deal_index + 1, players=players)

    _assert_board_has_52_distinct_cards(hand.board)

    _set_one_club_auction(hand)
    _play_out_fast(hand)
    _assert_completed_hand_is_consistent(hand)


def test_the_same_board_scores_the_same_at_two_tables(db: None) -> None:
    """复式同牌：同一副牌两桌打到同样的定约，结果必须一致。"""
    tournament = app.models.Tournament.objects.create(tempo_seconds=0)
    board, _ = app.models.Board.objects.get_or_create_from_display_number(
        display_number=1,
        tournament=tournament,
        group=app.models.common.PRACTICE_BOARD_GROUP,
    )

    hands = []
    for table_display_number, players in ((1, _four_players()), (2, _four_players())):
        hand = app.models.Hand.objects.create(
            board=board,
            table_display_number=table_display_number,
            North=players[0],
            East=players[1],
            South=players[2],
            West=players[3],
        )
        _set_one_club_auction(hand)
        _play_out_fast(hand)
        _assert_completed_hand_is_consistent(hand)
        hands.append(hand)

    first_score = hands[0].get_xscript().final_score()
    second_score = hands[1].get_xscript().final_score()
    assert first_score == second_score


def test_a_card_can_only_be_in_one_seat(db: None) -> None:
    """Dealing never duplicates or drops a card."""
    tournament = app.models.Tournament.objects.create(tempo_seconds=0)
    board, _ = app.models.Board.objects.get_or_create_from_display_number(
        display_number=1,
        tournament=tournament,
        group=app.models.common.PRACTICE_BOARD_GROUP,
    )

    seen: dict[Card, str] = {}
    for seat in Seat:
        for card in board.cards_for_seat(seat):
            assert card not in seen, f"{card} appears in both {seen.get(card)} and {seat}"
            seen[card] = str(seat)

    assert len(seen) == 52
