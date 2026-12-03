import django.db.models
import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.http import HttpResponseRedirect
from django.test import Client
from django.urls import reverse

import bridge.card
import bridge.contract
from app.models import Board, Call, Hand, Play, Player, Tournament

from .testutils import set_auction_to


def test_xscript_works_despite_caching_being_hard_yo(usual_setup: Hand) -> None:
    h1 = Hand.objects.first()
    assert h1 is not None

    assert len(h1.get_xscript().auction.player_calls) == 0

    c = Call.objects.create(serialized="1♣", hand=h1)
    c.save()

    assert len(h1.get_xscript().auction.player_calls) == 1

    Call.objects.create(serialized="Pass", hand=h1)
    Call.objects.create(serialized="Pass", hand=h1)
    Call.objects.create(serialized="Pass", hand=h1)

    assert len(h1.get_xscript().auction.player_calls) == 4

    assert list(h1.get_xscript().plays()) == []

    Play.objects.create(serialized="♦2", hand=h1)

    plays = list(h1.get_xscript().plays())
    assert len(plays) == 1
    assert plays[0].card.serialize() == "♦2"


def _no_voids(t: Tournament):
    deck = bridge.card.Card.deck()

    north_cards = []
    east_cards = []
    south_cards = []
    west_cards = []

    while deck:
        north_cards.append(str(deck.pop()))
        east_cards.append(str(deck.pop()))
        south_cards.append(str(deck.pop()))
        west_cards.append(str(deck.pop()))

    board = Board.objects.create(
        **{
            "dealer": "N",
            "display_number": (
                1
                + Board.objects.all().aggregate(django.db.models.Max("display_number", default=0))[
                    "display_number__max"
                ]
            ),
            "east_cards": "".join(east_cards),
            "ew_vulnerable": False,
            "north_cards": "".join(north_cards),
            "ns_vulnerable": True,
            "south_cards": "".join(south_cards),
            "tournament": t,
            "west_cards": "".join(west_cards),
        }
    )
    existing_hand = Hand.objects.first()

    assert existing_hand is not None

    for p in existing_hand.players():
        p.current_hand = None
        p.save()

    return Hand.objects.create(
        board=board,
        **{d: getattr(existing_hand, d) for d in existing_hand.direction_names},
        table_display_number=12345,
    )


def test_ppv_anon(usual_setup: Hand):
    c = Client()

    # Anonymous user
    response = c.post(reverse("app:play-post"), data={"card": "C2"})

    assert isinstance(response, HttpResponseRedirect)
    assert "/accounts/login/?next=/play/" in response.url


@pytest.fixture
def one_club_hand(db: None):
    call_command("loaddata", "usual_setup")

    hand = Hand.objects.first()
    assert hand is not None
    set_auction_to(bridge.contract.Bid(level=1, denomination=bridge.card.Suit.CLUBS), hand)

    return hand


def test_ppv_not_seated(usual_setup: Hand):
    c = Client()

    player, _ = Player.objects.get_or_create_synthetic()
    c.force_login(player.user)
    response = c.post(reverse("app:play-post"), data={"card": "C2"})
    assert response.status_code == 403
    assert "现在不在牌桌上" in response.text


def test_ppv_seated_but_not_my_turn(one_club_hand: Hand):
    c = Client()

    whose_turn = one_club_hand.player_who_may_play
    assert whose_turn is not None

    not_their_turn_player = Player.objects.exclude(pk=whose_turn.pk).first()
    assert not_their_turn_player is not None
    assert not_their_turn_player != whose_turn

    assert whose_turn.name == "Clint Eastwood"
    east_cards_string = getattr(one_club_hand.board, "east_cards")

    c.force_login(not_their_turn_player.user)
    response = c.post(reverse("app:play-post"), data={"card": east_cards_string[0:2]})
    assert response.status_code == 403
    assert "还没轮到" in response.text and "出牌" in response.text


def test_ppv_invalid_card(one_club_hand: Hand):
    c = Client()

    whose_turn = one_club_hand.player_who_may_play
    assert whose_turn is not None
    c.force_login(whose_turn.user)
    response = c.post(
        reverse("app:play-post"), data={"card": "not really a serialized card at all"}
    )
    assert response.status_code == 403
    assert "无法识别这张牌" in response.text


def test_ppv_my_turn_but_not_my_card(one_club_hand: Hand):
    c = Client()

    whose_turn = one_club_hand.player_who_may_play
    assert whose_turn is not None
    c.force_login(whose_turn.user)

    # My turn, but not my card
    north_cards_string = getattr(one_club_hand.board, "north_cards")
    response = c.post(
        reverse("app:play-post"),
        data={"card": north_cards_string[0:2]},
        headers={"accept": "application/json"},
    )
    assert response.status_code == 403
    assert "你手里没有" in response.text


def test_ppv_not_following_suit(db: None):
    c = Client()
    call_command("loaddata", "usual_setup")
    tournament = Tournament.objects.first()
    assert tournament is not None
    hand = _no_voids(tournament)
    set_auction_to(bridge.contract.Bid(level=1, denomination=bridge.card.Suit.CLUBS), hand)

    # One that works
    assert hand.player_who_may_play.name == "Clint Eastwood"

    # The `usual_setup` fixture leaves the bot switch on for the declarer, and
    # `_bots_follow` would play dummy's card for them the moment East leads. Turn it
    # off first so the next seat really is the human's to play badly.
    declarer_player = hand.model_declarer
    assert declarer_player is not None
    declarer_player.allow_bot_to_play_for_me = False
    declarer_player.save()

    c.force_login(hand.player_who_may_play.user)
    response = c.post(reverse("app:play-post"), data={"card": "C4"})
    assert response.status_code == 200

    declarer = hand.player_who_controls_seat(hand.next_seat_to_play, right_this_second=True)
    assert declarer.name == "Jeremy Northam"

    c.force_login(declarer.user)

    response = c.post(reverse("app:play-post"), data={"card": "D2"})
    assert response.status_code == 403
    assert "现在不能出" in response.text


def test_ppv_cannot_play_before_auction_settles(usual_setup: Hand):
    hand = usual_setup
    c = Client()
    for p in hand.players():
        c.force_login(p.user)
        response = c.post(reverse("app:play-post"), data={"card": "C4"})
        assert response.status_code == 403
        assert "现在不该任何人出牌" in response.text


def test_cpv_anonymous(usual_setup: Hand):
    c = Client()

    # Anonymous user
    response = c.post(reverse("app:call-post"), data={"call": "pass"})

    assert isinstance(response, HttpResponseRedirect)
    assert "/accounts/login/?next=/call/" in response.url


def test_cpv_not_a_player(usual_setup: Hand):
    c = Client()

    u = User.objects.create_user("voyeur")
    c.force_login(u)

    response = c.post(reverse("app:call-post"), data={"call": "pass"})

    assert isinstance(response, HttpResponseRedirect)
    assert response.url == "/"


# TODO -- almost identical to test_ppv_not_seated above
def test_cpv_not_seated(usual_setup: Hand):
    c = Client()

    player, _ = Player.objects.get_or_create_synthetic()
    c.force_login(player.user)
    response = c.post(reverse("app:call-post"), data={"call": "pass"})
    assert response.status_code == 403
    assert "现在不在牌桌上" in response.text


def test_cpv_seated_but_not_my_turn(usual_setup: Hand):
    c = Client()

    whose_turn = usual_setup.player_who_may_call
    assert whose_turn is not None
    assert whose_turn.name == "Jeremy Northam"

    not_their_turn_caller = Player.objects.exclude(pk=whose_turn.pk).first()
    assert not_their_turn_caller is not None

    c.force_login(not_their_turn_caller.user)

    response = c.post(reverse("app:call-post"), data={"call": "pass"})
    assert response.status_code == 403
    assert "还没轮到" in response.text and "叫牌" in response.text


def test_cpv_after_the_auction_is_over(usual_setup: Hand):
    hand = usual_setup
    set_auction_to(bridge.contract.Bid(level=1, denomination=bridge.card.Suit.CLUBS), hand)
    assert hand.player_who_may_call is None

    c = Client()
    c.force_login(hand.North.user)
    response = c.post(reverse("app:call-post"), data={"call": "pass"})
    assert response.status_code == 403
    assert "现在不该任何人叫牌" in response.text
