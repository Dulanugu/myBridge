"""PBN 导入导出：发牌不重不漏，导出再导入能对上。"""

from __future__ import annotations

import random

import pytest
from django.contrib import auth
from django.test import Client
from django.urls import reverse

import app.pbn
import app.rules
from app.models import Board, DirectorAction, Hand, Player, Tournament
from app.testutils import create_a_tournament, set_auction_to

_SUITS = ("♠", "♥", "♦", "♣")
_RANKS_HIGH_TO_LOW = "AKQJT98765432"


def _a_valid_deal_text(seed: int) -> str:
    deck = app.rules.Card.deck()
    random.Random(seed).shuffle(deck)
    hands = []
    for index in range(4):
        by_suit = {suit: [] for suit in _SUITS}
        for card in deck[index * 13 : (index + 1) * 13]:
            symbol = card.serialize()
            by_suit[symbol[0]].append(symbol[1:])
        hands.append(
            ".".join(
                "".join(sorted(by_suit[suit], key=_RANKS_HIGH_TO_LOW.index))
                for suit in _SUITS
            )
        )
    return "N:" + " ".join(hands)


TWO_DEALS = f"""\
[Event "test"]
[Board "1"]
[Dealer "N"]
[Vulnerable "None"]
[Deal "{_a_valid_deal_text(1)}"]

[Event "test"]
[Board "2"]
[Dealer "E"]
[Vulnerable "NS"]
[Deal "{_a_valid_deal_text(2)}"]
"""


def test_export_and_reparse_round_trips_the_deal(usual_setup: Hand) -> None:

    hand = usual_setup
    text = app.pbn.pbn_for_hand(hand)

    assert '[Event "myBridge' in text
    assert "[Deal \"N:" in text
    assert f'[Dealer "{hand.board.dealer}"]' in text

    parsed = app.pbn.parse_pbn(text)
    assert len(parsed) == 1
    deal = parsed[0]

    assert deal.display_number == hand.board.display_number
    assert deal.dealer == hand.board.dealer
    assert deal.ns_vulnerable == hand.board.ns_vulnerable
    assert deal.ew_vulnerable == hand.board.ew_vulnerable

    for direction, our_string in deal.cards_by_direction.items():
        assert len(our_string) == 26, direction
        cards = [our_string[i : i + 2] for i in range(0, 26, 2)]
        assert len(set(cards)) == 13, direction

    # 导出时的发牌文本原样出现在 PBN 里，说明解析回来的就是同一副牌。
    assert app.pbn.deal_string_from_board(hand.board) in text


def test_export_is_a_valid_pbn_with_the_players_names(usual_setup: Hand) -> None:
    text = app.pbn.pbn_for_hand(usual_setup)
    assert f'[North "{usual_setup.North.name}"]' in text
    assert f'[South "{usual_setup.South.name}"]' in text


def test_parse_rejects_a_deal_with_the_wrong_number_of_cards() -> None:
    bad = '[Board "1"]\n[Deal "N:AKQJ.T987.654.3 5.6.7.8 9.9.9.9 8.8.8.8"]\n'
    with pytest.raises(app.pbn.PBNError, match="13 张"):
        app.pbn.parse_pbn(bad)


def test_parse_rejects_duplicate_cards() -> None:
    thirteen = _RANKS_HIGH_TO_LOW
    bad = (
        f'[Board "1"]\n[Deal "N:'
        f"{thirteen}... {thirteen}... .{thirteen}.. ..{thirteen}." '"]\n'
    )
    with pytest.raises(app.pbn.PBNError, match="重复"):
        app.pbn.parse_pbn(bad)


def test_import_creates_numbered_boards(db: None) -> None:
    tournament = Tournament.objects.create()
    Board.objects.create(
        tournament=tournament,
        display_number=1,
        group="A",
        dealer="N",
        ns_vulnerable=False,
        ew_vulnerable=False,
        north_cards="".join(sorted(c.serialize() for c in app.rules.Card.deck()[0:13])),
        east_cards="".join(sorted(c.serialize() for c in app.rules.Card.deck()[13:26])),
        south_cards="".join(sorted(c.serialize() for c in app.rules.Card.deck()[26:39])),
        west_cards="".join(sorted(c.serialize() for c in app.rules.Card.deck()[39:52])),
    )

    boards = app.pbn.import_pbn_into_tournament(
        text=TWO_DEALS, tournament=tournament, group="P"
    )

    assert [b.display_number for b in boards] == [2, 3]
    assert all(b.group == "P" for b in boards)
    assert boards[0].dealer == "N"
    assert boards[0].ns_vulnerable is False
    assert boards[1].dealer == "E"
    assert boards[1].ns_vulnerable is True

    for board in boards:
        total = 0
        for seat in app.rules.Seat:
            cards = board.cards_for_seat(seat)
            assert len(cards) == 13
            total += len(cards)
        assert total == 52


@pytest.mark.django_db
def test_exporting_an_unfinished_hand_keeps_the_contract_without_a_result(
    usual_setup: Hand,
) -> None:
    """叫出定约但还没打完的牌局也能导出；Result 留空，而不是 500。"""
    hand = set_auction_to(app.rules.Bid.deserialize("1N"), usual_setup)
    assert not hand.is_complete

    text = app.pbn.pbn_for_hand(hand)

    assert '[Contract "1N"]' in text
    assert '[Result ""]' in text
    assert '[Declarer "' in text

    parsed = app.pbn.parse_pbn(text)
    assert len(parsed) == 1


@pytest.mark.django_db
def test_a_hand_pbn_download_is_refused_while_the_hand_is_in_play(usual_setup: Hand) -> None:
    hand = set_auction_to(app.rules.Bid.deserialize("1N"), usual_setup)
    assert not hand.is_complete

    c = Client()
    c.force_login(hand.North.user)
    response = c.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))

    assert response.status_code == 403
    assert "[Deal" not in response.content.decode()


def test_a_hand_pbn_download_respects_who_may_see_it(usual_setup: Hand) -> None:
    hand = usual_setup
    c = Client()
    c.force_login(hand.North.user)

    response = c.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert response.status_code == 403

    anonymous = Client().get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert anonymous.status_code == 403

    staff = auth.models.User.objects.create_user("pbn-staff", is_staff=True)
    c.force_login(staff)
    response = c.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/plain")
    assert '[Deal "N:' in response.content.decode()


@pytest.mark.django_db
def test_a_running_tournament_pbn_is_for_the_director_only(usual_setup: Hand) -> None:
    tournament = usual_setup.board.tournament

    c = Client()
    c.force_login(usual_setup.North.user)
    assert c.get(reverse("app:tournament-pbn", kwargs={"pk": tournament.pk})).status_code == 403

    usual_setup.North.is_director = True
    usual_setup.North.save()
    c.force_login(usual_setup.North.user)
    response = c.get(reverse("app:tournament-pbn", kwargs={"pk": tournament.pk}))
    assert response.status_code == 200


@pytest.mark.django_db
def test_a_completed_tournament_pbn_is_public() -> None:
    tournament = create_a_tournament(
        stage="complete", num_pairs=4, boards_per_round_per_table=1
    )
    response = Client().get(reverse("app:tournament-pbn", kwargs={"pk": tournament.pk}))
    assert response.status_code == 200
    assert response.content.decode().count("[Deal ") >= 1


@pytest.mark.django_db
def test_import_requires_a_director(db: None) -> None:
    tournament = Tournament.objects.create()
    player = Player.objects.create_synthetic()
    c = Client()
    c.force_login(player.user)

    response = c.post(
        reverse("app:director-import-pbn", kwargs={"pk": tournament.pk}),
        {"pbn_text": TWO_DEALS, "group": "P"},
    )
    assert response.status_code == 403
    assert not Board.objects.filter(tournament=tournament, group="P").exists()


@pytest.mark.django_db
def test_a_director_can_import_and_it_is_logged(db: None) -> None:
    tournament = Tournament.objects.create()
    director = Player.objects.create_synthetic()
    director.is_director = True
    director.save()

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-import-pbn", kwargs={"pk": tournament.pk}),
        {"pbn_text": TWO_DEALS, "group": "P"},
    )
    assert response.status_code == 302
    assert Board.objects.filter(tournament=tournament, group="P").count() == 2
    assert DirectorAction.objects.filter(
        actor=director, kind=DirectorAction.KIND_IMPORT_PBN, tournament=tournament
    ).exists()


@pytest.mark.django_db
def test_a_bad_import_says_so_and_creates_nothing(db: None) -> None:
    tournament = Tournament.objects.create()
    director = Player.objects.create_synthetic()
    director.is_director = True
    director.save()

    c = Client()
    c.force_login(director.user)
    response = c.post(
        reverse("app:director-import-pbn", kwargs={"pk": tournament.pk}),
        {"pbn_text": "not a pbn at all", "group": "P"},
    )
    assert response.status_code == 302
    assert not Board.objects.filter(tournament=tournament, group="P").exists()


@pytest.mark.django_db
def test_a_seated_player_may_not_export_the_whole_deal_mid_play() -> None:
    """PBN carries all four hands; opening the table is not enough to export it."""
    tournament = create_a_tournament(stage="playing", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().first()
    assert hand is not None

    seated = Client()
    seated.force_login(hand.North.user)
    response = seated.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert response.status_code == 403
    assert "[Deal" not in response.content.decode()

    assert Client().get(reverse("app:hand-pbn", kwargs={"pk": hand.pk})).status_code == 403

    director = Player.objects.create(
        user=auth.models.User.objects.create_user("pbn-director"), is_director=True
    )
    as_director = Client()
    as_director.force_login(director.user)
    response = as_director.get(reverse("app:hand-pbn", kwargs={"pk": hand.pk}))
    assert response.status_code == 200
    assert "[Deal" in response.content.decode()


@pytest.mark.django_db
def test_exported_contract_tags_are_not_duplicated() -> None:
    """The library writes one Contract/Result/Declarer trio; we must not add another.

    Duplicates made our own importer read the library's `?` default instead of the
    real value (it took the first occurrence).
    """
    tournament = create_a_tournament(stage="complete", num_pairs=2, boards_per_round_per_table=1)
    hand = tournament.hands().filter(is_complete=True).first()
    assert hand is not None

    text = app.pbn.pbn_for_hand(hand)

    assert text.count("[Contract ") == 1
    assert text.count("[Result ") == 1
    assert text.count("[Declarer ") == 1
