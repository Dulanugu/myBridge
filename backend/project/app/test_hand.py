from __future__ import annotations

import collections
from typing import Any

import pytest
from django.contrib import auth
from django.test import Client
from django.urls import reverse

from bridge.card import Card, Rank
from bridge.card import Suit as libSuit
from bridge.contract import Bid as libBid
from bridge.contract import Pass as libPass
from bridge.seat import Seat as libSeat
from bridge.table import Player as libPlayer

from .models import AuctionError, Board, Hand, Player, board, hand
from .models.hand import PlayError
from .testutils import create_a_tournament, play_out_hand, set_auction_to
from .views.hand import (
    _bidding_box_context_for_hand,
    _bidding_box_HTML_for_hand_for_player,
)


def test_keeps_accurate_transcript(usual_setup: Hand) -> None:
    h = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.CLUBS), h)

    assert len(h.get_xscript().tricks) == 0

    declarer = h.declarer
    assert declarer is not None
    first_players_seat = declarer.seat.lho()
    first_player = h.players_by_direction_letter[first_players_seat.value]
    first_players_cards = first_player.dealt_cards()

    first_card = first_players_cards[0]

    h.add_play_from_model_player(player=first_player, card=first_card)
    h = Hand.objects.get(pk=h.pk)
    assert len(h.get_xscript().tricks) == 1
    first_trick = h.get_xscript().tricks[0]
    first_play = first_trick.plays[0]
    assert first_play.card == first_card

    # I don't check that the two player's *hands* are equal because the library is stupid
    assert first_play.seat == first_player.libraryThing().seat
    players_remaining_cards = h.players_remaining_cards(player=first_player.libraryThing()).cards
    assert players_remaining_cards is not None
    assert len(players_remaining_cards) == 12
    assert first_play.card not in players_remaining_cards


def test_rejects_illegal_calls(usual_setup: Hand) -> None:
    h = usual_setup

    caller = h.auction.allowed_caller()
    assert caller is not None

    def next_caller(current_caller):
        table = h.auction.table
        return table.get_lho(current_caller)

    h.add_call(call=libBid.deserialize("Pass"))

    caller = next_caller(caller)
    assert caller is not None

    one_notrump = libBid.deserialize("1N")
    assert one_notrump is not None

    h.add_call(call=one_notrump)

    caller = next_caller(caller)
    assert caller is not None

    with pytest.raises(AuctionError):
        h.add_call(call=libBid.deserialize("1N"))

    h.add_call(call=libBid.deserialize("Double"))

    calls = h.calls.all()

    assert "Pass" in str(calls[0])
    assert "one notrump" in str(calls[1])
    assert "Double" in str(calls[2])


def test_cards_by_player(usual_setup: Hand) -> None:
    h = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.CLUBS), h)
    assert h.auction.declarer is not None
    assert h.auction.declarer.seat == libSeat.NORTH

    east = Player.objects.get_by_name(name="Clint Eastwood")

    before = set(h.current_cards_by_seat()[libSeat.EAST])
    assert len(before) == 13  # just checkin' :-)

    diamond_two = Card(suit=libSuit.DIAMONDS, rank=Rank(2))
    h.add_play_from_model_player(player=east, card=diamond_two)
    h = Hand.objects.get(pk=h.pk)

    after = set(h.current_cards_by_seat()[libSeat.EAST])
    assert before - after == {diamond_two}
    for seat in (libSeat.NORTH, libSeat.SOUTH, libSeat.WEST):
        assert len(h.current_cards_by_seat()[seat]) == 13


def _bidding_box_as_seen_by(h: Hand, as_seen_by: Player | libPlayer) -> str:
    from app.models.utils import assert_type

    if isinstance(as_seen_by, libPlayer):
        as_seen_by = Player.objects.get_by_name(as_seen_by.name)
    assert_type(as_seen_by, Player)
    assert isinstance(as_seen_by, Player)

    return _bidding_box_HTML_for_hand_for_player(h, as_seen_by)


def _partition_button_values(bb_html: str) -> tuple[list[str], list[str]]:
    disabled_buttons: list[str] = []
    active_buttons: list[str] = []
    bb_html_lines = bb_html.split("\n")

    def value(html: str) -> str:
        import re

        m = re.search(r'value="(.*?)"', html)
        assert m is not None, html
        return m.group(1)

    for line in bb_html_lines:
        if "<button" not in line:
            continue
        if " disabled" in line:
            disabled_buttons.append(value(line))
        else:
            active_buttons.append(value(line))

    return disabled_buttons, active_buttons


def test_bidding_box_html_completed_auction(usual_setup: Hand) -> None:
    h = usual_setup

    # First case: completed auction, contract is one diamond, not doubled.
    set_auction_to(libBid(level=1, denomination=libSuit.DIAMONDS), h)
    # set_auction_to has set the declarer to be the dealer.

    assert h.auction.found_contract

    # The auction is settled, so no bidding box.
    assert h.player_who_may_play is not None
    bb_str = _bidding_box_as_seen_by(h, h.player_who_may_play)

    # TODO -- actually parse the HTML; look for a div whose id is #bidding-box, and assert that *either*
    # - there is no such div; or else
    # - it's empty
    assert "btn-primary" not in bb_str


def test_bidding_box_html_one_call(usual_setup: Hand) -> None:
    h = usual_setup

    # Second case: auction in progress, only call is one diamond.
    allowed_caller = h.auction.allowed_caller()
    assert allowed_caller is not None
    assert allowed_caller.name == "Jeremy Northam"

    from app.models import logged_queries

    allowed_caller = h.auction.allowed_caller()
    assert allowed_caller is not None

    h.add_call(
        call=libBid(level=1, denomination=libSuit.DIAMONDS),
    )

    with logged_queries():
        allowed_caller = h.auction.allowed_caller()
        assert allowed_caller is not None
        assert allowed_caller.name == "Clint Eastwood"

    east = Player.objects.get_by_name("Clint Eastwood")
    bbc_html = _bidding_box_context_for_hand(as_viewed_by=east, hand=h)["bidding_box_buttons"]
    disabled, _active = _partition_button_values(bbc_html)
    assert set(disabled) == {"1♣", "1♦", "Redouble"}


def test_bidding_box_html_two_calls(usual_setup: Hand) -> None:
    h = usual_setup
    # Third case: as above but with one more "Pass".

    def ac() -> libPlayer:
        rv = h.auction.allowed_caller()
        assert rv is not None
        return rv

    h.add_call(
        call=libBid(level=1, denomination=libSuit.DIAMONDS),
    )
    h.add_call(
        call=libPass,
    )

    allowed_caller = h.auction.allowed_caller()
    assert allowed_caller is not None
    assert allowed_caller.name == "J.D. Souther"

    south = Player.objects.get_by_name("J.D. Souther")
    bbc_html = _bidding_box_context_for_hand(as_viewed_by=south, hand=h)["bidding_box_buttons"]
    # you cannot double your own partner.
    disabled, _active = _partition_button_values(bbc_html)

    assert set(disabled) == {
        "1♣",
        "1♦",
        "Double",
        "Redouble",
    }
    east = Player.objects.get_by_name("Clint Eastwood")
    bbc_html = _bidding_box_context_for_hand(as_viewed_by=east, hand=h)["bidding_box_buttons"]

    disabled, _active = _partition_button_values(bbc_html)
    assert len(disabled) == 38, f"{east} shouldn't be allowed to call at all"


def test_buttons_can_only_be_pressed_once(usual_setup: Hand) -> None:
    """Hammering a call used to send it again and again, once per click.

    `data-once` + `hx-sync="this:drop"` makes the browser drop in-flight repeats.
    """
    h = usual_setup
    caller = h.auction.allowed_caller()
    assert caller is not None
    player = Player.objects.get_by_name(caller.name)
    bbc_html = _bidding_box_context_for_hand(as_viewed_by=player, hand=h)["bidding_box_buttons"]

    assert 'data-once' in bbc_html
    assert 'hx-sync="this:drop"' in bbc_html


def test_current_trick(usual_setup: Hand) -> None:
    h = usual_setup
    # Nobody done played nothin'
    assert not h.current_trick

    set_auction_to(libBid(level=1, denomination=libSuit.DIAMONDS), h)
    libDeclarer = h.declarer
    assert libDeclarer is not None
    # TODO -- add a "lho" method to model.Player
    first_players_seat = libDeclarer.seat.lho()
    first_player = h.players_by_direction_letter[first_players_seat.value]
    first_players_cards = first_player.dealt_cards()

    dummy = h.model_dummy
    assert dummy is not None
    dummys_cards = dummy.dealt_cards()

    first_card = first_players_cards[0]
    h.add_play_from_model_player(player=first_player, card=first_card)

    assert h.current_trick is not None
    assert len(h.current_trick) == 1
    tt = h.current_trick[-1]
    assert tt.card == first_card

    second_card = dummys_cards[0]
    model_declarer = h.model_declarer
    assert model_declarer is not None
    h.add_play_from_model_player(player=model_declarer, card=second_card)

    assert len(h.current_trick) == 2
    tt = h.current_trick[-1]
    assert tt.card == second_card


def test_next_seat_to_play(usual_setup: Hand) -> None:
    h = usual_setup

    assert h.next_seat_to_play is None, "There's been no auction, so nobody can play"

    set_auction_to(libBid(level=1, denomination=libSuit.DIAMONDS), h)

    assert h.declarer is not None
    assert h.declarer.seat == libSeat.NORTH
    assert h.next_seat_to_play is not None
    assert h.next_seat_to_play.name == "East"


def test_sends_message_on_auction_completed(
    usual_setup: Hand, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = usual_setup

    sent_events_by_channel: dict[str, list[Any]] = collections.defaultdict(list)

    def send_event(*, channel, event_type, data, **kwargs):
        sent_events_by_channel[channel].append(data)

    monkeypatch.setattr(hand, "send_event", send_event)
    set_auction_to(libBid(level=1, denomination=libSuit.DIAMONDS), h)

    first_player = Player.objects.first()
    assert first_player is not None
    assert any("contract" in e for e in sent_events_by_channel[f"player:json:{first_player.pk}"])
    assert any("contract" in e for e in sent_events_by_channel[f"table:html:{h.pk}"])


def test_board_attributes_from_display_number():
    with pytest.raises(AssertionError):
        board.board_attributes_from_display_number(display_number=0, rng_seeds=[])

    class N_S:
        pass

    class E_W:
        pass

    class All:
        pass

    # See https://en.wikipedia.org/wiki/Board_%28bridge%29#Set_of_boards
    expectations_by_board_number = {
        1: ["N", None],
        2: ["E", N_S],
        3: ["S", E_W],
        4: ["W", All],
        5: ["N", N_S],
        6: ["E", E_W],
        7: ["S", All],
        8: ["W", None],
        9: ["N", E_W],
        10: ["E", All],
        11: ["S", None],
        12: ["W", N_S],
        13: ["N", All],
        14: ["E", None],
        15: ["S", N_S],
        16: ["W", E_W],
    }

    for dn in range(1, 32):
        expected = expectations_by_board_number[(dn - 1) % 16 + 1]

        # e.g.
        # {
        #     "dealer": "N",
        #     "display_number": 1,
        #     "east_cards": "♣5♣7♣J♦6♦9♦T♦J♦Q♥4♥6♥7♠4♠T",
        #     "ew_vulnerable": False,
        #     "north_cards": "♣2♣6♦2♦5♦K♦A♥2♥9♠3♠6♠9♠J♠Q",
        #     "ns_vulnerable": False,
        #     "south_cards": "♣4♣8♣9♣A♦3♦8♥3♥5♥8♥T♠7♠8♠A",
        #     "west_cards": "♣3♣T♣Q♣K♦4♦7♥J♥Q♥K♥A♠2♠5♠K",
        # }
        actual = board.board_attributes_from_display_number(display_number=dn, rng_seeds=[])
        expected_vuln = None
        match [actual["ew_vulnerable"], actual["ns_vulnerable"]]:
            case [False, False]:
                expected_vuln = None
            case [False, True]:
                expected_vuln = N_S
            case [True, False]:
                expected_vuln = E_W
            case [True, True]:
                expected_vuln = All
            case _:
                assert False, f"wtf is {actual=}"

        simplified_actual = [actual["dealer"], expected_vuln]

        assert simplified_actual == expected


@pytest.mark.django_db
def test_predictable_shuffles():
    attrs1_empty = board.board_attributes_from_display_number(display_number=1, rng_seeds=[])
    attrs2_empty = board.board_attributes_from_display_number(display_number=2, rng_seeds=[])

    # Same  'cuz we used the same random seeds
    for k in ("north_cards", "east_cards", "south_cards", "west_cards"):
        assert attrs1_empty[k] == attrs2_empty[k]

    attrs1_golly = board.board_attributes_from_display_number(
        display_number=1, rng_seeds=[b"golly"]
    )

    for k in ("ns_vulnerable", "ew_vulnerable", "dealer"):
        assert attrs1_empty[k] == attrs1_golly[k]

    # Cards are different
    for k in ("north_cards", "east_cards", "south_cards", "west_cards"):
        assert attrs1_empty[k] != attrs1_golly[k]


def test_declarer_hint_visible_on_dummys_turn(usual_setup: Hand) -> None:
    h = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.DIAMONDS), h)

    declarer = h.model_declarer
    dummy = h.model_dummy
    assert declarer is not None
    assert dummy is not None

    # Opening lead: LHO of declarer plays first
    lib_declarer = h.declarer
    assert lib_declarer is not None
    opening_leader_seat = lib_declarer.seat.lho()
    opening_leader = h.players_by_direction_letter[opening_leader_seat.value]
    opening_leaders_cards = opening_leader.dealt_cards()
    h.add_play_from_model_player(player=opening_leader, card=opening_leaders_cards[0])

    # Now it's dummy's turn to play, but declarer controls dummy's hand
    assert h.next_seat_to_play == dummy.libraryThing().seat

    assert declarer.is_my_turn_to_interact(), (
        "Declarer should see the hint button when it's dummy's turn to play"
    )


def _render_hand_page_for(player: Player, h: Hand) -> str:
    # Play for yourself, so the bot toggle doesn't independently hide the button.
    player.allow_bot_to_play_for_me = False
    player.save()
    assert not player.effective_allow_bot_to_play_for_me

    client = Client()
    assert client.login(username=player.name, password=".")
    response = client.get(reverse("app:hand-dispatch", kwargs={"pk": h.pk}), follow=True)
    return response.content.decode()


def test_saving_a_finished_hand_leaves_its_players_where_they_are(db: None) -> None:
    """Saving a hand must not seat anybody at it.

    `Hand.save` used to point all four players' `current_hand` at the hand being saved, so
    saving a hand they had finished -- from the admin site, or from the
    `update_redundant_fields` management command -- pulled them off the hand they were
    playing at the time.
    """
    the_tournament = create_a_tournament(stage="playing", boards_per_round_per_table=2)

    finished = the_tournament.hands().filter(table_display_number=1).first()
    assert finished is not None
    play_out_hand(finished)

    live = the_tournament.hands().filter(table_display_number=1).last()
    assert live is not None
    assert live.pk != finished.pk
    assert Player.objects.filter(current_hand=live).count() == 4

    # The sort of thing somebody does on the admin site.
    finished.open_access = not finished.open_access
    finished.save()

    assert Player.objects.filter(current_hand=live).count() == 4
    assert not Player.objects.filter(current_hand=finished).exists()


def test_creating_a_hand_still_seats_its_players(db: None) -> None:
    the_tournament = create_a_tournament(stage="playing", boards_per_round_per_table=2)

    for hand_ in the_tournament.hands():
        seated = Player.objects.filter(current_hand=hand_)
        assert set(seated) == set(hand_.players())


def test_deleting_a_hand_clears_the_seat_instead_of_the_account(db: None) -> None:
    """A Hand is a transient row; the people at it are accounts and must survive.

    `Player.current_hand` is SET_NULL for exactly this reason.  It used to be CASCADE,
    so deleting a tournament (from the admin page, a room teardown, a purge) cascaded
    through the hands and deleted the players sitting there -- which is to say, their
    accounts.
    """
    tournament = create_a_tournament(stage="playing", boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    seated_pks = {p.pk for p in Player.objects.filter(current_hand=hand)}
    assert len(seated_pks) == 4

    hand.delete()

    assert Player.objects.filter(pk__in=seated_pks).count() == 4
    assert not Player.objects.filter(pk__in=seated_pks, current_hand__isnull=False).exists()


def test_is_abandoned_splitsville(usual_setup: Hand, everybodys_password: str) -> None:
    assert Hand.objects.count() > 0

    for h in Hand.objects.all():
        assert not h.is_abandoned

    h = Hand.objects.first()
    assert h is not None
    assert not h.is_complete

    for dir_ in h.direction_names:
        assert getattr(h, dir_, None) is not None

    north: Player | None = h.North
    assert north is not None

    south: Player | None = north.partner
    assert south is not None

    north.break_partnership()
    assert not north.currently_seated
    assert not south.currently_seated

    h = Hand.objects.get(pk=h.pk)
    assert h.is_abandoned

    message = h.abandoned_because
    assert "left" in message
    assert north.name in message or south.name in message


def test_is_abandoned_defection(usual_setup: Hand, everybodys_password: str) -> None:
    h = Hand.objects.first()
    assert h is not None

    north: Player | None = h.North
    assert north is not None

    south: Player | None = north.partner
    assert south is not None

    north.break_partnership()

    # Now put north and south into some other hand
    new_player_names = ["e2", "w2"]
    for name in new_player_names:
        Player.objects.create(
            user=auth.models.User.objects.create(username=name, password=everybodys_password),
        )

    Player.objects.get_by_name("e2").partner_with(Player.objects.get_by_name("w2"))

    board, _ = Board.objects.get_or_create_from_display_number(
        display_number=Board.objects.count() + 1,
        group="A",
        tournament=h.board.tournament,
    )
    Hand.objects.create(
        board=board,
        North=north,
        East=Player.objects.get_by_name("e2"),
        South=south,
        West=Player.objects.get_by_name("w2"),
        table_display_number=h.table_display_number,
    )

    h = Hand.objects.get(pk=h.pk)
    assert h.is_abandoned

    message = h.abandoned_because

    assert north.name in message or south.name in message
    assert "left" in message


def test_add_call_refuses_a_call_on_behalf_of_the_wrong_player(usual_setup: Hand) -> None:
    h = usual_setup
    on_turn = h.player_who_may_call
    assert on_turn is not None
    someone_else = next(p for p in h.players() if p != on_turn)

    with pytest.raises(AuctionError, match="还没轮到 .* 叫牌"):
        h.add_call(call=libPass, player=someone_else)
    assert h.call_set.count() == 0

    h.add_call(call=libPass, player=on_turn)
    assert h.call_set.count() == 1


def test_add_play_refuses_a_card_the_player_does_not_hold(usual_setup: Hand) -> None:
    # The ai-bot only catches this app's PlayError, so the library's must not escape.
    h = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.CLUBS), h)

    declarer = h.declarer
    assert declarer is not None
    on_lead = h.players_by_direction_letter[declarer.seat.lho().value]
    someone_else = next(p for p in h.players() if p != on_lead)

    with pytest.raises(PlayError, match="你手里没有"):
        h.add_play_from_model_player(player=on_lead, card=someone_else.dealt_cards()[0])
    assert h.play_set.count() == 0


def test_a_stale_cached_transcript_is_rebuilt_before_the_next_write(usual_setup: Hand):
    hand = usual_setup
    stale = hand.get_xscript()
    hand.add_call(call=libPass)

    # Put the older transcript back, as a losing writer in a race would.
    hand._cache_set(stale)

    fresh = Hand.objects.get(pk=hand.pk)
    fresh.add_call(call=libPass)
    assert len(fresh.get_xscript().auction.player_calls) == 2


def test_only_the_declarer_gets_the_dummy_hand_panel(usual_setup: Hand) -> None:
    """Dummy is face-up for everybody, but only the declarer plays those cards.

    A defender used to get a second copy of dummy's hand in their own hand area,
    labelled "由你代打", which made it look like they were expected to play it.
    """
    h = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.CLUBS), h)

    declarer = h.declarer
    assert declarer is not None
    leader_seat = declarer.seat.lho()
    leader = h.players_by_direction_letter[leader_seat.value]
    legal = h.get_xscript().legal_cards(
        some_cards=h.get_xscript().dealt_cards_by_seat[leader_seat]
    )
    h.add_play_from_model_player(player=leader, card=legal[0])
    assert h.get_xscript().num_plays == 1, "the opening lead should expose dummy"

    declarer_player = h.players_by_direction_letter[declarer.seat.value]
    assert h.dummy is not None
    dummy_player = h.players_by_direction_letter[h.dummy.seat.value]
    defender = next(
        p
        for p in h.players()
        if p not in (declarer_player, dummy_player, leader)
    )

    declarer_html = _render_hand_page_for(declarer_player, h)
    assert "由你代打" in declarer_html

    defender_html = _render_hand_page_for(defender, h)
    assert "由你代打" not in defender_html
    assert 'class="dummy-hand"' not in defender_html
