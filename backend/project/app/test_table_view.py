import pytest
from pytest_django import Settings

import app.readers
import app.visibility
from bridge.card import Card, Suit
from bridge.contract import Bid, Pass
from bridge.seat import Seat

from .models import Hand
from .testutils import set_auction_to
from django.templatetags.static import static

from .views.hand import RANK_FILE_LABEL, SUIT_LETTER_BY_NAME, _hand_HTML_for_seat


def test_table_display_skeleton(usual_setup: Hand) -> None:
    h: Hand = usual_setup
    set_auction_to(Bid(level=1, denomination=Suit.CLUBS), h)

    ds = app.readers.get_display_skeleton(hand=h)
    for dir_ in Seat:
        assert ds[dir_].textual_summary == "13 cards"

    assert not ds[Seat.NORTH].this_hands_turn_to_play
    assert ds[Seat.EAST].this_hands_turn_to_play
    assert not ds[Seat.SOUTH].this_hands_turn_to_play
    assert not ds[Seat.WEST].this_hands_turn_to_play


def expect_visibility(expectation_array, hand: Hand) -> None:
    __tracebackhide__ = True

    for seat in hand.players_by_direction_letter:
        for viewer in hand.players_by_direction_letter:
            actual = app.visibility.may_see_cards(
                hand=hand,
                seat=Seat(seat),
                viewer=hand.players_by_direction_letter[viewer],
            )
            seat_index = "NESW".index(seat)
            viewer_index = "NESW".index(viewer)
            if actual != expectation_array[seat_index][viewer_index]:
                pytest.fail(
                    f"{hand.players_by_direction_letter[viewer]} {'can' if actual else 'can not'} see {Seat(seat)} "
                )


def test_hand_visibility_one(usual_setup: Hand) -> None:
    h1 = usual_setup
    set_auction_to(Bid(level=1, denomination=Suit.CLUBS), h1)

    assert str(h1.auction.status) == "one Club played by Jeremy Northam, sitting North"

    expect_visibility(
        [
            # n, e, s, w <-- viewers
            [1, 0, 0, 0],  # n seat
            [0, 1, 0, 0],  # e
            [0, 0, 1, 0],  # s
            [0, 0, 0, 1],  # w
        ],
        hand=h1,
    )

    # Make the opening lead
    h1.add_play_from_model_player(
        player=h1.players_by_direction_letter[Seat.EAST.value],
        card=Card.deserialize("D2"),
    )

    # Now the dummy (south) is visible
    expect_visibility(
        [
            # n, e, s, w <-- viewers
            [1, 0, 0, 0],  # n seat
            [0, 1, 0, 0],  # e
            [1, 1, 1, 1],  # s
            [0, 0, 0, 1],  # w
        ],
        hand=h1,
    )


def test_hand_visibility_two(two_boards_one_is_complete: Hand) -> None:
    h = two_boards_one_is_complete

    expect_visibility(
        [
            # n, e, s, w <-- viewers
            [1, 1, 1, 1],  # n seat
            [1, 1, 1, 1],  # e
            [1, 1, 1, 1],  # s
            [1, 1, 1, 1],  # w
        ],
        hand=h,
    )


def test_hand_controlability(usual_setup: Hand, settings: Settings) -> None:
    h = usual_setup

    def expect_controlability(expectation_array):
        __tracebackhide__ = True
        for seat in h.players_by_direction_letter:
            for viewer in h.players_by_direction_letter:
                actual = app.visibility.may_control_seat(
                    hand=h,
                    seat=Seat(seat),
                    viewer=h.players_by_direction_letter[viewer],
                )
                seat_index = "NESW".index(seat)
                viewer_index = "NESW".index(viewer)

                if actual != expectation_array[seat_index][viewer_index]:
                    pytest.fail(
                        f"{h.players_by_direction_letter[viewer]} {'can' if actual else 'can not'} control {seat=} "
                    )

    # Nobody can control any cards, since the auction isn't settled
    expect_controlability(
        [
            # n, e, s, w
            [0, 0, 0, 0],  # n
            [0, 0, 0, 0],  # e
            [0, 0, 0, 0],  # s
            [0, 0, 0, 0],  # w
        ]
    )

    set_auction_to(Bid(level=1, denomination=Suit.CLUBS), h)
    assert str(h.auction.status) == "one Club played by Jeremy Northam, sitting North"

    # Only opening leader can control his cards
    expect_controlability(
        [
            # n, e, s, w
            [0, 0, 0, 0],  # n
            [0, 1, 0, 0],  # e
            [0, 0, 0, 0],  # s
            [0, 0, 0, 0],  # w
        ]
    )

    # Make the opening lead
    h.add_play_from_model_player(
        player=h.players_by_direction_letter[Seat.EAST.value],
        card=Card.deserialize("D2"),
    )

    # Now declarer (north) can control the dummy (south).
    expect_controlability(
        [
            # n, e, s, w <-- viewers
            [0, 0, 0, 0],  # n seat
            [0, 0, 0, 0],  # e
            [1, 0, 0, 0],  # s
            [0, 0, 0, 0],  # w
        ]
    )


def test_pushed_seat_html_hides_cards_from_everyone_but_their_owner(usual_setup: Hand) -> None:
    """`_hand_HTML_for_seat` is what we push over SSE, one seat at a time.

    It used to render whatever seat it was asked for, whoever the recipient was, and
    relied on the caller addressing the message to the right player. Now it asks
    `app.visibility.may_see_cards` itself.
    """
    h = usual_setup
    north = h.players_by_direction_letter["N"]
    east = h.players_by_direction_letter["E"]
    one_of_norths_cards = h.board.cards_for_direction_letter("N")[0]
    # Card faces are <img> tags pointing at the CC0 artwork in static/app/cards/.
    card_label = RANK_FILE_LABEL.get(
        int(one_of_norths_cards.rank.value), str(int(one_of_norths_cards.rank.value))
    )
    visible_face = (
        f'<img class="pcard-face" src="'
        f"{static(f'app/cards/{card_label}{SUIT_LETTER_BY_NAME[one_of_norths_cards.suit.name()]}.svg')}"
        f'"'
    )

    for viewer, expected_to_see in ((north, True), (east, False)):
        html = _hand_HTML_for_seat(
            hand=h,
            seat=Seat.NORTH,
            viewer=viewer,
            viewer_may_control_this_seat=False,
        )
        assert (visible_face in html) == expected_to_see, f"{viewer} saw the wrong thing"
        # Hidden hands render face-down card backs, not the old "13 cards" text.
        assert ("card-back" in html) != expected_to_see


def test_rejects_calls_after_auction_is_settled(usual_setup: Hand) -> None:
    h = usual_setup
    set_auction_to(Bid(level=1, denomination=Suit.CLUBS), h)

    # Not legal because the auction is over
    with pytest.raises(Exception):
        h.add_call(call=Pass)
