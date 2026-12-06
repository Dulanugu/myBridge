"""裁判改座位：把人换回正确的方位，或者让电脑替某个座位把这一副打完。"""

import pytest
from django.contrib.auth import models as auth_models
from django.test import Client

import app.models
from app.practice import advance_bots
from app.testutils import create_a_tournament, set_auction_to
from bridge.card import Suit as libSuit
from bridge.contract import Bid as libBid


def _a_director(name: str = "seat_dir") -> app.models.Player:
    user = auth_models.User.objects.create_user(name)
    return app.models.Player.objects.create(user=user, is_director=True)


def _a_hand() -> app.models.Hand:
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None
    return hand


@pytest.mark.django_db
def test_the_director_can_swap_the_two_partners_at_a_seat() -> None:
    """Which of a pair is North is not stored anywhere else -- it is read off the hand."""
    hand = _a_hand()
    north, south, east, west = hand.North, hand.South, hand.East, hand.West

    hand.reseat({"North": south, "South": north, "East": east, "West": west})

    hand.refresh_from_db()
    assert (hand.North, hand.South) == (south, north)
    assert hand.North.current_direction() == "North"
    assert hand.South.current_direction() == "South"
    assert hand == north.current_hand, "swapping seats must not unseat anybody"


@pytest.mark.django_db
def test_the_director_can_swap_the_two_pairs_round() -> None:
    """North/South as a pair move to East/West: legal, and scoring follows the seats."""
    hand = _a_hand()
    north, south, east, west = hand.North, hand.South, hand.East, hand.West

    hand.reseat({"North": east, "South": west, "East": north, "West": south})

    hand.refresh_from_db()
    assert {hand.North.pk, hand.South.pk} == {east.pk, west.pk}


@pytest.mark.django_db
def test_reseating_refuses_to_split_a_partnership() -> None:
    """Half of each pair on each side would score the board for two non-partnerships."""
    hand = _a_hand()
    before = (hand.North.pk, hand.South.pk, hand.East.pk, hand.West.pk)

    with pytest.raises(app.models.HandError, match="搭档"):
        hand.reseat(
            {"North": hand.East, "South": hand.South, "East": hand.North, "West": hand.West}
        )

    hand.refresh_from_db()
    assert (hand.North.pk, hand.South.pk, hand.East.pk, hand.West.pk) == before


@pytest.mark.django_db
def test_reseating_refuses_a_stranger() -> None:
    """Only the four people already at the table; no seat-jumping from outside."""
    hand = _a_hand()
    outsider = app.models.Player.objects.create_synthetic()

    with pytest.raises(app.models.HandError, match="四个人"):
        hand.reseat(
            {"North": outsider, "South": hand.South, "East": hand.East, "West": hand.West}
        )


@pytest.mark.django_db
def test_a_director_can_let_the_computer_finish_a_seat() -> None:
    """The player keeps their seat and their score; the AI just plays their cards."""
    hand = _a_hand()

    for seat in ("North", "East", "South", "West"):
        player = hand.set_bot_playing(seat=seat, playing=True)
        player.refresh_from_db()
        assert player.effective_allow_bot_to_play_for_me
        assert getattr(hand, seat) == player, "the computer must not replace the player"

    before = hand.call_set.count() + hand.play_set.count()
    advance_bots(hand)
    hand.refresh_from_db()
    assert hand.call_set.count() + hand.play_set.count() > before, "the table did not move"


def test_a_human_seat_can_be_given_back(usual_setup: app.models.Hand) -> None:
    """`create_a_tournament` seats robots; a real player may have the seat back."""
    hand = usual_setup
    north = hand.North
    assert not north.synthetic

    hand.set_bot_playing(seat="North", playing=True)
    north.refresh_from_db()
    assert north.effective_allow_bot_to_play_for_me

    hand.set_bot_playing(seat="North", playing=False)
    north.refresh_from_db()
    assert not north.effective_allow_bot_to_play_for_me


@pytest.mark.django_db
def test_a_robot_seat_has_no_owner_to_hand_back_to() -> None:
    """Turning the bot off for a synthetic player would wedge the board, so say so."""
    hand = _a_hand()
    assert hand.North.synthetic

    with pytest.raises(app.models.HandError, match="本来就是电脑"):
        hand.set_bot_playing(seat="North", playing=False)


@pytest.mark.django_db
def test_a_player_can_swap_places_with_their_partner() -> None:
    """Choosing which of the two seats at your side of the table is yours."""
    hand = _a_hand()
    north = hand.North
    partner = hand.South

    assert hand.swap_with_partner(north) == "South"

    hand.refresh_from_db()
    assert hand.South == north
    assert hand.North == partner
    assert north.current_direction() == "South", "the seat is read off the hand"
    assert partner.current_direction() == "North"


@pytest.mark.django_db
def test_swapping_seats_tells_every_page_at_the_table_to_reload(monkeypatch) -> None:
    """Two of the four players now hold different cards; their pages must re-read."""
    import app.models.hand

    sent: list[dict[str, object]] = []
    monkeypatch.setattr(app.models.hand, "send_event", lambda *a, **kw: sent.append(kw))

    hand = _a_hand()
    hand.swap_with_partner(hand.North)

    reloads = [
        event
        for event in sent
        if event["channel"] == f"table:html:{hand.pk}"
        and isinstance(event["data"], dict)
        and event["data"].get("reseated") is True
    ]
    assert reloads, "nobody was told to reload"


def test_a_player_cannot_swap_once_the_play_has_started(usual_setup: app.models.Hand) -> None:
    """Once the opening lead is down, dummy and declarer are set; swapping only confuses."""
    hand = usual_setup
    set_auction_to(libBid(level=1, denomination=libSuit.CLUBS), hand)

    declarer = hand.declarer
    assert declarer is not None
    leader_seat = declarer.seat.lho()
    leader = hand.players_by_direction_letter[leader_seat.value]
    legal = hand.get_xscript().legal_cards(
        some_cards=hand.get_xscript().dealt_cards_by_seat[leader_seat]
    )
    hand.add_play_from_model_player(player=leader, card=legal[0])
    assert hand.get_xscript().num_plays == 1

    with pytest.raises(app.models.HandError, match="开牌"):
        hand.swap_with_partner(hand.North)


@pytest.mark.django_db
def test_the_hand_page_offers_the_swap_to_the_players_only() -> None:
    hand = _a_hand()
    client = Client()

    client.force_login(hand.North.user)
    body = client.get(f"/hand/{hand.pk}/").content.decode()
    assert f"/hand/{hand.pk}/swap-seats/" in body

    north_before = hand.North
    response = client.post(f"/hand/{hand.pk}/swap-seats/")
    assert response.status_code == 302
    hand.refresh_from_db()
    assert hand.South == north_before

    # Somebody who is not at this table cannot use it.
    outsider = auth_models.User.objects.create_user("swapper")
    app.models.Player.objects.create(user=outsider)
    client.force_login(outsider)
    assert f"/hand/{hand.pk}/swap-seats/" not in client.get(f"/hand/{hand.pk}/").content.decode()


@pytest.mark.django_db
def test_the_seat_form_is_director_only() -> None:
    hand = _a_hand()
    client = Client()
    client.force_login(_a_director().user)

    body = client.get(f"/hand/{hand.pk}/").content.decode()
    assert "座位（裁判）" in body
    assert f"/hand/{hand.pk}/director/seats/" in body

    # A plain spectator gets the same page without the panel.
    spectator = auth_models.User.objects.create_user("noseat")
    app.models.Player.objects.create(user=spectator)
    client.force_login(spectator)
    assert "座位（裁判）" not in client.get(f"/hand/{hand.pk}/").content.decode()

    response = client.post(
        f"/hand/{hand.pk}/director/seats/",
        {"action": "bot", "seat": "North", "playing": "1"},
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_the_director_form_saves_a_swap_and_logs_it() -> None:
    hand = _a_hand()
    north, south = hand.North, hand.South
    client = Client()
    client.force_login(_a_director("logging_dir").user)

    response = client.post(
        f"/hand/{hand.pk}/director/seats/",
        {
            "seat_North": str(south.pk),
            "seat_South": str(north.pk),
            "seat_East": str(hand.East.pk),
            "seat_West": str(hand.West.pk),
        },
    )

    assert response.status_code == 302
    assert response.url == f"/hand/{hand.pk}/"
    hand.refresh_from_db()
    assert (hand.North, hand.South) == (south, north)
    assert app.models.DirectorAction.objects.filter(
        hand=hand, kind=app.models.DirectorAction.KIND_RESEAT
    ).exists()
